Last updated: 2026-11-24

# Backup and restore

Disaster recovery for n8n Agency itself: its database, its data volume and its encryption key. The in-app Backup view, which snapshots n8n workflow definitions, is a different thing and is covered in [backups.md](backups.md).

## What to back up

All three, taken together. A restore that misses one is incomplete.

| What | Where | Holds |
|---|---|---|
| PostgreSQL | Volume `postgres-data` (every Compose shape), PVC `data-entstack-postgres-0` (Kubernetes) | Accounts, orgs, memberships, sessions, API keys, ingest tokens, IdP config, workspaces, errors, n8n events, messages, traces, LLM Cost samples, queue and worker samples, alerts, promotion and agent runs, module installs. Since 2026-11-24 also the n8n instance list, the secret store (encrypted) and its scopes, MCP servers, feature switches, assistant config, the remaining settings, Docker hosts, clusters, module endpoints and credential mirrors |
| Data volume | `dashboard-data` (dashboard-only compose), `agd-data` (platform Compose and local Podman), PVC `entstack-agd-data` (Kubernetes), mounted at `/app/data` | `ssh_known_hosts`, `k8s/`, `template_state/`, installed modules and `modules-lock.json`, the Harness vault `workspace/`, workflow snapshots `backups/`, `price_book.json`, the legacy `users.json` and `api_keys.json`, and the archived `*.json.imported-<date>` files |
| Encryption key | `data/.secret_key`, or the `SECRET_KEY` environment variable when set | The one key for every Fernet value: the secret store, stored n8n API keys and owner passwords, OIDC client secrets, SAML SP keys, TOTP secrets. All of those are now in Postgres |

Where the key lives per shape:

| Shape | Key location |
|---|---|
| Dashboard-only compose | `data/.secret_key` inside the data volume, unless `.env` sets `SECRET_KEY` |
| `deploy/enterprise-stack` | `AGD_SECRET_KEY` in `.env` |
| `deploy/enterprise-stack-k8s` | Key `AGD_SECRET_KEY` in Secret `entstack-platform` |
| `deploy/local-podman` | `AGD_SECRET_KEY` in `.env` |

When the key comes from the environment, the data volume alone cannot be decrypted. Back up that `.env` or Secret and store it like a private key.

Since 2026-10-24 accounts, sessions and API keys are in Postgres, not in `users.json` and `api_keys.json`. A data-volume backup without the database loses every account. A database restore without the key loses every TOTP secret and every stored credential.

Since 2026-11-24 the instance list and the secret store are in Postgres too (issue #30). Copying `data/config.json` and `data/secrets.json` no longer backs them up: after the first boot of this release those files do not exist. The database dump is the backup of instances and secrets, and it is only readable with the encryption key.

### The `*.json.imported-<date>` files

On the first boot of this release each of `config.json`, `secrets.json`, `secret_scope.json`, `docker_hosts.json`, `clusters.json`, `module-endpoints.json` and `credential_mirrors.json` is imported into its tables and renamed to `<name>.imported-<UTC date>`, for example `secrets.json.imported-2026-11-24`. The app never reads a renamed file again and never deletes it.

- They are a snapshot of the day of the import, not a backup. Anything added or changed since is only in Postgres.
- `secrets.json.imported-<date>` and `config.json.imported-<date>` hold the secrets and keys as they were, encrypted with the same key. Treat them like the old files. Once a database dump taken after the import exists and the recovery drill below passes, remove them from the data volume.
- To go back to a build from before 2026-11-24, rename them back (drop the `.imported-<date>` suffix). Changes made since the import are not in them.

### Restoring an old backup into this release

A data-volume tarball from before 2026-11-24 still has `config.json` and `secrets.json`.

- Into an empty database: restore the tarball, start the app. The files are imported on that boot, as on an upgrade.
- Next to a database that already holds instances or secrets: the files are not read. The log says `<file> exists but <tables> already holds rows; the file is not read` on every boot until the file is renamed or removed. The database wins. To take the file's content instead, restore the database dump that belongs to that tarball.

An unreadable file stops start-up (`state store start-up failed, refusing to start`) and is left in place. Fix or remove the file and start again.

n8n's own workflows, credentials and executions are not part of this. Back up n8n separately. In the platform packages n8n shares the PostgreSQL server (database `n8n`), so `pg_dumpall` there covers its database; the n8n encryption key is in `.env` (Compose) or Secret `entstack-n8n-core` (Kubernetes).

## Dashboard-only compose (`docker-compose.yml`, project `agdenterprise`)

Backup:

```bash
docker compose stop dashboard
docker run --rm -v agdenterprise_dashboard-data:/data -v "$PWD":/out alpine \
  tar czf /out/agd-data-$(date +%F).tgz -C /data .
docker compose exec -T postgres pg_dump -U agd -d agd -Fc > agd-db-$(date +%F).dump
docker compose start dashboard
```

The tarball includes `.secret_key`. Keep `.env` as well; it holds `POSTGRES_PASSWORD` and any `SECRET_KEY` override.

Restore onto a fresh host:

```bash
docker compose up -d postgres
docker compose exec -T postgres pg_restore -U agd -d agd --clean --if-exists < agd-db-YYYY-MM-DD.dump
docker run --rm -v agdenterprise_dashboard-data:/data -v "$PWD":/in alpine \
  sh -c "cd /data && tar xzf /in/agd-data-YYYY-MM-DD.tgz"
docker compose up -d
```

Restore the data volume before the first start of `dashboard`. If the app starts on an empty volume it writes a new `.secret_key`, and nothing from the old install decrypts until the original is put back.

Migrations run at boot, so a dump from an older schema is brought forward.

## Platform package, Docker Compose (`deploy/enterprise-stack/`)

`./backups` is mounted at `/backup` in the Postgres container.

```bash
docker compose exec postgres sh -c 'pg_dumpall -U postgres > /backup/all-$(date +%F).sql'
docker run --rm -v entstack_agd-data:/data -v "$PWD/backups":/out alpine \
  tar czf /out/agd-data-$(date +%F).tgz -C /data .
```

`pg_dumpall` covers the `n8n`, `agd` and `infisical` databases and the roles. Also keep:

- `.env`: every generated password, `AGD_SECRET_KEY`, `AGD_ADMIN_TOKEN`, the n8n encryption key and the Infisical keys.
- Volume `bootstrap-state`: without it a re-run of the bootstrap creates a second set of Infisical identities.

Restore: bring up `postgres` on an empty volume, load the dump with `psql -U postgres -f /backup/all-YYYY-MM-DD.sql` inside the container, untar the data volume as above (volume `entstack_agd-data`), put `.env` back, then `docker compose up -d`.

## Platform package, Kubernetes (`deploy/enterprise-stack-k8s/`)

```bash
kubectl -n entstack exec entstack-postgres-0 -- sh -c 'pg_dumpall -U postgres' > all-$(date +%F).sql
kubectl -n entstack exec deploy/entstack-agd -- tar czf - -C /app/data . > agd-data-$(date +%F).tgz
kubectl -n entstack get secret entstack-platform entstack-n8n-core entstack-n8n-db entstack-n8n-runners entstack-n8n-license -o yaml > secrets-$(date +%F).yaml
```

The Secrets file holds the Postgres passwords, `AGD_SECRET_KEY`, `AGD_ADMIN_TOKEN` and the n8n encryption key. Store it like a private key.

Restore order: Secrets, then `install.sh` (it keeps existing Secrets), then Postgres (`psql -U postgres -f` into the StatefulSet), then the data volume (untar into the `entstack-agd` pod under `/app/data`), then restart the `entstack-agd` Deployment.

## Local Podman (`deploy/local-podman/`)

Same procedure as the dashboard-only compose, with `podman` in place of `docker`, service `agd` and the volumes `agd-data` and `postgres-data` of project `agd-local`. The key is `AGD_SECRET_KEY` in `.env`.

## Recovery drill

On a throwaway host or namespace:

1. Restore with the steps above.
2. Sign in. In `local` or `cloud` mode a working login proves the database restore; a user with MFA proves the key as well.
3. Settings, Instances lists every instance with its key hint. Run a connection test on one; a decrypt failure in the log (`fernet decrypt failed`) means the key is wrong. An empty instance list with working logins means the dump predates 2026-11-24 and its `config.json` was not restored into the data volume before the first start.
4. Errors shows history.
5. The startup log must not contain `Generated new SECRET_KEY`.

If logins work but stored credentials fail, the key was not restored. If neither accounts, instances nor history are there, the database was not restored.
