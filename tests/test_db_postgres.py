"""The compatibility layer against a real Postgres.

Roughly a hundred inherited call sites were written for aiosqlite: they pass a
params tuple, use `?` placeholders, and read `.rowcount` / `.lastrowid` off the
returned cursor. asyncpg offers none of that. These tests pin the shim that
keeps those call sites working, because the failure mode is silent (empty
results, a None id) rather than an exception.
"""

import pytest


async def _one(db, sql, params=None):
    rows = await db.fetch(sql, params)
    return rows[0] if rows else None


# -- Schema -----------------------------------------------------------------


async def test_migrations_produced_the_expected_schema(test_db):
    names = {
        r["tablename"]
        for r in await test_db.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )
    }
    # A representative slice of each migration: baseline, foundation, alters.
    assert {"errors", "instances", "health_checks"} <= names
    assert {"tenants", "users", "sessions", "audit_log"} <= names
    assert "schema_migrations" in names


async def test_migrations_are_recorded_and_idempotent(test_db):
    from backend.db import run_migrations

    applied = [
        r["version"]
        for r in await test_db.fetch("SELECT version FROM schema_migrations ORDER BY version")
    ]
    assert applied == sorted(applied)
    assert applied, "no migrations recorded"
    assert await run_migrations(test_db) == []


async def test_default_tenant_is_seeded(test_db):
    row = await _one(test_db, "SELECT slug, plan FROM tenants WHERE id = ?", ("default",))
    assert row["slug"] == "default"


# -- Placeholders and params ------------------------------------------------


async def test_question_mark_placeholders_bind_positionally(test_db):
    await test_db.execute(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status, response_ms) "
        "VALUES (?, ?, ?, ?)",
        ("api", "http://x/health", "ok", 12),
    )
    row = await _one(
        test_db,
        "SELECT endpoint_url, status, response_ms FROM health_checks WHERE endpoint_name = ?",
        ("api",),
    )
    assert (row["endpoint_url"], row["status"], row["response_ms"]) == (
        "http://x/health",
        "ok",
        12,
    )


async def test_a_literal_question_mark_is_not_a_placeholder(test_db):
    await test_db.execute(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, 'http://x/?q=1', ?)",
        ("api", "ok"),
    )
    row = await _one(test_db, "SELECT endpoint_url FROM health_checks")
    assert row["endpoint_url"] == "http://x/?q=1"


# -- lastrowid --------------------------------------------------------------


async def test_lastrowid_returns_the_generated_serial_id(test_db):
    first = await test_db.execute(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
        ("a", "u", "ok"),
    )
    second = await test_db.execute(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
        ("b", "u", "ok"),
    )
    assert isinstance(first.lastrowid, int)
    assert second.lastrowid == first.lastrowid + 1


async def test_lastrowid_returns_a_caller_supplied_text_id(test_db):
    r = await test_db.execute(
        "INSERT INTO users (id, display_name) VALUES (?, ?)",
        ("u-1", "alice"),
    )
    assert r.lastrowid == "u-1"


async def test_a_rejected_insert_does_not_double_write(test_db):
    """The RETURNING retry must never insert twice."""
    import asyncpg

    await test_db.execute(
        "INSERT INTO users (id, display_name) VALUES (?, ?)",
        ("u-1", "alice"),
    )
    with pytest.raises(asyncpg.UniqueViolationError):
        await test_db.execute(
            "INSERT INTO users (id, display_name) VALUES (?, ?)",
            ("u-1", "alice"),
        )
    row = await _one(test_db, "SELECT count(*) AS n FROM users")
    assert row["n"] == 1


# -- rowcount ---------------------------------------------------------------


async def test_rowcount_reflects_rows_actually_touched(test_db):
    for name in ("a", "b", "c"):
        await test_db.execute(
            "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
            (name, "u", "ok"),
        )
    r = await test_db.execute("UPDATE health_checks SET status = ? WHERE status = ?", ("bad", "ok"))
    assert r.rowcount == 3
    r = await test_db.execute("DELETE FROM health_checks WHERE endpoint_name = ?", ("a",))
    assert r.rowcount == 1


async def test_rowcount_is_zero_when_nothing_matches(test_db):
    r = await test_db.execute("UPDATE health_checks SET status = ? WHERE endpoint_name = ?", ("x", "nope"))
    assert r.rowcount == 0


# -- Cursor shape -----------------------------------------------------------


async def test_execute_works_as_an_async_context_manager(test_db):
    await test_db.execute(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
        ("a", "u", "ok"),
    )
    async with test_db.execute("SELECT status FROM health_checks WHERE endpoint_name = ?", ("a",)) as cur:
        assert (await cur.fetchone())["status"] == "ok"
        assert len(await cur.fetchall()) == 1


async def test_fetchone_is_none_when_there_is_no_match(test_db):
    async with test_db.execute("SELECT 1 FROM health_checks WHERE endpoint_name = ?", ("nope",)) as cur:
        assert await cur.fetchone() is None


async def test_rows_support_both_index_and_key_access(test_db):
    """Inherited code reads rows both ways; asyncpg Records must cover it."""
    await test_db.execute(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
        ("a", "u", "ok"),
    )
    row = await _one(test_db, "SELECT endpoint_name, status FROM health_checks")
    assert row["endpoint_name"] == "a"
    assert row[0] == "a"
    assert dict(row) == {"endpoint_name": "a", "status": "ok"}


async def test_executemany_inserts_every_row(test_db):
    await test_db.executemany(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
        [("a", "u", "ok"), ("b", "u", "ok"), ("c", "u", "ok")],
    )
    assert (await _one(test_db, "SELECT count(*) AS n FROM health_checks"))["n"] == 3


async def test_a_cte_is_read_not_silently_swallowed(test_db):
    await test_db.execute(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
        ("a", "u", "ok"),
    )
    row = await _one(
        test_db,
        "WITH recent AS (SELECT * FROM health_checks) SELECT count(*) AS n FROM recent",
    )
    assert row["n"] == 1


# -- Timestamps -------------------------------------------------------------


async def test_timestamps_stay_strings_in_the_inherited_format(test_db):
    """Inherited code slices and JSON-serialises these, so they must not be datetimes."""
    await test_db.execute(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
        ("a", "u", "ok"),
    )
    ts = (await _one(test_db, "SELECT checked_at FROM health_checks"))["checked_at"]
    assert isinstance(ts, str)
    assert len(ts) == 19 and ts[4] == "-" and ts[10] == " "


async def test_timestamps_are_comparable_as_strings(test_db):
    """Ordering and range filters on these columns are string comparisons."""
    await test_db.executemany(
        "INSERT INTO health_checks (endpoint_name, endpoint_url, status, checked_at) VALUES (?, ?, ?, ?)",
        [
            ("old", "u", "ok", "2020-01-01 00:00:00"),
            ("new", "u", "ok", "2030-01-01 00:00:00"),
        ],
    )
    rows = await test_db.fetch(
        "SELECT endpoint_name FROM health_checks WHERE checked_at > ? ORDER BY checked_at",
        ("2025-01-01 00:00:00",),
    )
    assert [r["endpoint_name"] for r in rows] == ["new"]


# -- Isolation --------------------------------------------------------------


async def test_each_test_starts_from_a_clean_table(test_db):
    """Guards the TRUNCATE in the fixture; a leak here poisons other tests."""
    assert (await _one(test_db, "SELECT count(*) AS n FROM health_checks"))["n"] == 0
    assert (await _one(test_db, "SELECT count(*) AS n FROM users"))["n"] == 0


# -- Cursor close -----------------------------------------------------------


async def test_cursor_close_is_accepted(test_db):
    """Five inherited call sites await cur.close(); aiosqlite cursors have it."""
    async with test_db.execute("SELECT 1 AS n") as cur:
        assert (await cur.fetchone())["n"] == 1
        await cur.close()

    cur = await test_db.execute("SELECT 1 AS n")
    await cur.close()


# -- Transactions -----------------------------------------------------------


async def test_transaction_commits_on_clean_exit(test_db):
    async with test_db.transaction() as tx:
        await tx.execute(
            "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
            ("a", "u", "ok"),
        )
    assert (await _one(test_db, "SELECT count(*) AS n FROM health_checks"))["n"] == 1


async def test_transaction_rolls_back_every_statement_on_error(test_db):
    """The whole point: a partial failure must leave nothing behind.

    A pooled execute("BEGIN") cannot do this. It opens a transaction on a
    connection that is returned to the pool immediately, so the statements
    that follow run outside it and survive the failure.
    """
    with pytest.raises(RuntimeError):
        async with test_db.transaction() as tx:
            await tx.execute(
                "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
                ("a", "u", "ok"),
            )
            await tx.execute(
                "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
                ("b", "u", "ok"),
            )
            raise RuntimeError("import failed halfway")

    assert (await _one(test_db, "SELECT count(*) AS n FROM health_checks"))["n"] == 0


async def test_a_database_error_inside_a_transaction_rolls_back(test_db):
    import asyncpg

    with pytest.raises(asyncpg.PostgresError):
        async with test_db.transaction() as tx:
            await tx.execute(
                "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
                ("a", "u", "ok"),
            )
            await tx.execute("INSERT INTO health_checks (nope) VALUES (?)", ("x",))

    assert (await _one(test_db, "SELECT count(*) AS n FROM health_checks"))["n"] == 0


async def test_reads_inside_a_transaction_see_its_own_writes(test_db):
    async with test_db.transaction() as tx:
        await tx.execute(
            "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
            ("a", "u", "ok"),
        )
        rows = await tx.fetch("SELECT endpoint_name FROM health_checks")
        assert [r["endpoint_name"] for r in rows] == ["a"]


async def test_transaction_can_nest(test_db):
    """A pinned handle nests as a savepoint rather than deadlocking on itself."""
    async with test_db.transaction() as tx:
        async with tx.transaction() as inner:
            await inner.execute(
                "INSERT INTO health_checks (endpoint_name, endpoint_url, status) VALUES (?, ?, ?)",
                ("a", "u", "ok"),
            )
    assert (await _one(test_db, "SELECT count(*) AS n FROM health_checks"))["n"] == 1


async def test_insert_into_an_id_less_table_inside_a_transaction(test_db):
    """The RETURNING id probe must not poison an enclosing transaction."""
    async with test_db.transaction() as tx:
        await tx.execute("INSERT INTO note_links (src, dst) VALUES (?, ?)", ("x", "y"))
        await tx.execute("INSERT INTO note_links (src, dst) VALUES (?, ?)", ("x", "z"))
    assert (await _one(test_db, "SELECT count(*) AS n FROM note_links"))["n"] == 2


async def test_on_conflict_do_nothing_reports_zero_rows(test_db):
    await test_db.execute("INSERT INTO note_links (src, dst) VALUES (?, ?) ON CONFLICT DO NOTHING", ("a", "b"))
    r = await test_db.execute("INSERT INTO note_links (src, dst) VALUES (?, ?) ON CONFLICT DO NOTHING", ("a", "b"))
    assert r.rowcount == 0


# -- Migration lock ---------------------------------------------------------


async def test_run_migrations_waits_for_the_migration_lock(test_db):
    """A replica that starts while another migrates waits, then finds nothing pending."""
    import asyncio

    import asyncpg

    from backend.db import MIGRATION_LOCK_KEY, dsn, run_migrations

    holder = await asyncpg.connect(dsn())
    try:
        await holder.execute("SELECT pg_advisory_lock($1)", MIGRATION_LOCK_KEY)
        task = asyncio.create_task(run_migrations(test_db))
        done, _ = await asyncio.wait({task}, timeout=0.5)
        assert not done, "migrations ran while another session held the lock"
        await holder.execute("SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_KEY)
        assert await asyncio.wait_for(task, timeout=15) == []
    finally:
        await holder.close()


async def test_run_migrations_releases_the_lock_when_a_migration_fails(test_db, tmp_path, monkeypatch):
    """The lock is freed in a finally, on the connection that still holds the session."""
    import asyncpg

    from backend import db as db_module

    bad = tmp_path / "999_boom.sql"
    bad.write_text("SELECT 1/0;", encoding="utf-8")
    monkeypatch.setattr(db_module, "_discover_migrations", lambda: [("999", "boom", bad)])

    other = await asyncpg.connect(db_module.dsn())
    try:
        async with test_db.pool.acquire() as conn:
            with pytest.raises(asyncpg.DivisionByZeroError):
                await db_module.run_migrations(db_module.Database(test_db.pool, conn))
            # conn is still checked out, so only the explicit unlock can have freed it.
            assert await other.fetchval("SELECT pg_try_advisory_lock($1)", db_module.MIGRATION_LOCK_KEY) is True
            await other.execute("SELECT pg_advisory_unlock($1)", db_module.MIGRATION_LOCK_KEY)
        assert await test_db.fetch("SELECT version FROM schema_migrations WHERE version = '999'") == []
    finally:
        await other.close()
