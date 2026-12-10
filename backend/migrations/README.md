# Migrations

Numbered SQL migration files applied at app startup by `backend.db.run_migrations()`.

## Naming

```
NNN_forward-name.sql       — applied in ascending NNN order
NNN_rollback.sql           — documentation/manual rollback; NOT run automatically
```

## Rules

- `NNN` is zero-padded (3 digits min). Monotonic; never reuse a number.
- Forward migrations must be **idempotent**. Use `CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`, `INSERT ... ON CONFLICT DO NOTHING`, `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` (PostgreSQL).
- Rollbacks are **not run** by the runner; they exist for ops + docs. Pair every forward file with a rollback file even if the rollback is a no-op (explain why in a comment).

## PostgreSQL notes

- DDL is transactional; each migration file runs in one transaction, so a failed file leaves nothing half-applied.
- Applied versions are recorded in `schema_migrations (version, name)` by `backend.db.run_migrations()`.
- The runner holds a session advisory lock (`MIGRATION_LOCK_KEY` in `backend/db.py`) while it applies files, so replicas that start together apply each migration once.
- This fork is PostgreSQL only. Older files still carry SQLite-era comments; the runner ignores them.

## Forward-only discipline

- Every migration ships in at least one tagged release before it can be altered. If you need to change schema, write a new migration.
- `tests/conftest_db.py` applies every migration to a fresh schema once per test session, so a migration that fails to apply fails the suite. A migration that rewrites data gets its own test that seeds rows, deletes its `schema_migrations` row and replays it (`tests/test_billing_role_migration.py`).
