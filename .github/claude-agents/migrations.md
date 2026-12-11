---
name: migrations
paths: backend/migrations/**, backend/db.py, backend/database.py, backend/state_store.py
max_turns: 30
---
Database migrations and schema only. Flag: a migration that is not numbered next in sequence or edits one already
released; one that loses data (drop, narrowing type change, NOT NULL without a default or backfill on a table with
rows); a long lock on a large table (rewriting ALTER, index without CONCURRENTLY where the code allows it) without a
note; a new tenant-owned table without its org column, foreign key and index; a migration that is not idempotent where
the runner can retry it; code that reads a column before the migration that adds it runs, or still reads one a
migration drops; and enum or constraint changes that existing rows violate. Check the test schema setup in
tests/conftest_db.py still matches.
