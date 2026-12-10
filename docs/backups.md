Last updated: 2026-11-22

# Scheduled workflow backups

The in-app backups module: the Backup view snapshots n8n workflow definitions on a schedule. It does not back up n8n Agency itself; disaster recovery for the database, data volume and encryption key is in [backup-restore.md](backup-restore.md).

Code: `backend/modules/backups/` (`service.py`, `remote.py`, `router.py`), driven by `backend/scheduler.py`.

## What it covers

- Workflow definitions of every connected n8n instance, one JSON snapshot per instance per run.
- Not covered: n8n credentials, executions, or anything in n8n Agency's own Postgres.

## Schedule

Off by default. In the **Scheduled Backups** card of the Backup view:

1. Toggle **Enabled**.
2. Set the interval in hours (1 to 720, default 24), the snapshots kept per instance (1 to 500, default 14), and optionally active workflows only.
3. Save. The schedule applies at once, no restart.
4. **Back up now** runs a snapshot on demand.

Each run writes `data/backups/<instance_id>/<timestamp>.json`, then prunes that instance's folder to the retention count, newest kept. An unreachable instance does not stop the others. Snapshots of an instance that was later removed stay listed, flagged "removed instance".

Settings persist in Postgres (`app_settings`, key `backups`). The scheduler is in-process, so runs happen only while the app is up. Run one app replica; each replica would back up into its own data volume.

## Offsite copy (S3-compatible)

Local snapshots sit in the same volume as the app. Expand **Offsite destination** to also push each snapshot to S3-compatible storage (AWS S3, Cloudflare R2, Backblaze B2, Wasabi, MinIO). The local snapshot is always written first; an upload failure is recorded per instance and does not remove the local copy.

The image installs the `s3` extra (minio-py). A source install needs `pip install -e '.[s3]'`.

1. Put the access key ID and secret access key in the Secrets view and reference them as `$NAME`. Only the reference names are stored in the settings and returned by the API.
2. Set the bucket, an optional prefix, the endpoint URL (blank for AWS) and the region.
3. Optional: **Mirror retention offsite** (default on, applies the same keep-N to the bucket) and **Encrypt before upload** (default off).
4. **Test connection**, then Save.

Objects are written as `{prefix}{instance_id}/{timestamp}.json`. A private LAN endpoint is allowed; the cloud instance-metadata addresses are refused. `AGD_TLS_VERIFY=false` applies here too.

With encryption on, objects are Fernet-encrypted with the install key and named `.json.enc`. Reading one back needs the same key, so back the key up ([backup-restore.md](backup-restore.md)). Local snapshots are not encrypted.

Offsite is push only. To restore an offsite snapshot, download the object from the provider and use the **Restore from Backup** card in the same view.

## API

All routes need the operator role.

| Route | Purpose |
|---|---|
| `GET /api/backups/settings`, `PUT /api/backups/settings` | Read and change the schedule and offsite settings |
| `POST /api/backups/test-remote` | Test the offsite destination |
| `GET /api/backups` | List snapshots, limited to the selected workspace's instances |
| `POST /api/backups/run` | Run now |
| `GET /api/backups/{instance_id}/{filename}` | Download |
| `DELETE /api/backups/{instance_id}/{filename}` | Delete |

The list honors the workspace scope. The job itself backs up every connected instance regardless of scope.

Settings changes, manual runs and deletes write `agd.audit` lines: `backups.settings_updated`, `backups.run`, `backups.deleted`.
