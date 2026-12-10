"""Postgres fixtures for the Enterprise test suite.

Enterprise is Postgres-only, so tests run against a real Postgres. What is
under test here is driver behaviour (placeholder conversion, rowcount parsing,
RETURNING for lastrowid); a fake would only assert the fake.

Migrations run once per session. Each test then gets a TRUNCATE and a re-seed
rather than a rebuilt schema, which keeps per-test cost to one statement.
"""

import asyncio
import os
from unittest.mock import patch

import pytest

TEST_DSN = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://agd:agdtest@127.0.0.1:55432/agd_test"
)

START_HINT = (
    "Postgres is not reachable at " + TEST_DSN + ".\n"
    "The Enterprise suite needs a real database. Start one with:\n"
    "  docker run -d --name agd-test-pg -p 127.0.0.1:55432:5432 \\\n"
    "    -e POSTGRES_USER=agd -e POSTGRES_PASSWORD=agdtest \\\n"
    "    -e POSTGRES_DB=agd_test postgres:16\n"
    "Point elsewhere with TEST_DATABASE_URL."
)


async def _migrate_fresh():
    """Drop and rebuild the test schema, returning its truncatable tables."""
    import asyncpg

    from backend.db import close_db, get_db, run_migrations

    conn = await asyncpg.connect(TEST_DSN)
    await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    await conn.close()

    db = await get_db()
    await run_migrations(db)
    names = [
        r["tablename"]
        for r in await db.fetch(
            "SELECT tablename FROM pg_tables "
            "WHERE schemaname = 'public' AND tablename <> 'schema_migrations'"
        )
    ]
    await close_db()
    return names


@pytest.fixture(scope="session")
def pg_schema():
    """Migrate the test database once per session."""
    os.environ["DATABASE_URL"] = TEST_DSN
    try:
        return asyncio.run(_migrate_fresh())
    except OSError as exc:  # refused, unreachable, DNS
        pytest.fail(START_HINT + "\n\nUnderlying error: " + str(exc), pytrace=False)


@pytest.fixture()
async def test_db(tmp_data_dir, pg_schema):
    """Provide a migrated, empty database carrying only the default tenant."""
    from backend.db import close_db, get_db

    os.environ["DATABASE_URL"] = TEST_DSN
    db = await get_db()
    if pg_schema:
        await db.execute(
            "TRUNCATE TABLE " + ", ".join(pg_schema) + " RESTART IDENTITY CASCADE"
        )
    await db.execute(
        "INSERT INTO tenants (id, name, slug, plan) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (id) DO NOTHING",
        ("default", "Default", "default", "free"),
    )
    await db.execute(
        "INSERT INTO orgs (id, slug, name, plan) VALUES ('default', 'default', 'Default', 'license') "
        "ON CONFLICT (id) DO NOTHING"
    )
    await db.execute(
        "INSERT INTO workspaces (id, org_id, name, color) VALUES ('default', 'default', 'Default', '#ff6d5a') "
        "ON CONFLICT (id) DO NOTHING"
    )

    # State stores read and write this database for the length of the test.
    from backend import state_store

    state_store.bind()

    # backend.database.get_db() returns this module attribute, so patching it
    # is what routes application code at the test database.
    try:
        with patch("backend.database._db", db):
            yield db
    finally:
        state_store.unbind()

    await close_db()


@pytest.fixture(autouse=True)
def reset_db_globals():
    """Drop any pool left over from another test's event loop.

    pytest-asyncio gives each test its own loop, but the pool is a module
    global. A pool built on a closed loop fails at acquire time with a bare
    AttributeError from the proactor, nowhere near the test that leaked it,
    so the globals are cleared around every test rather than only around the
    ones that ask for a database.
    """
    import backend.database as database_module
    import backend.db as db_module
    from backend import state_store

    db_module._pool = None
    db_module._db = None
    database_module._db = None
    state_store.unbind()
    yield
    state_store.unbind()
    db_module._pool = None
    db_module._db = None
    database_module._db = None
