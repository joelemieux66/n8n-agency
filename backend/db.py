"""PostgreSQL database layer for AGDEnterprise.

Enterprise runs Postgres only. AgeniusDesk CE keeps SQLite; this fork does not
carry both dialects, because supporting two means every query is written twice
and tested twice.

Public surface (unchanged from the SQLite layer, deliberately):
    get_db()               -> Database (pool-backed, DB-API-ish)
    execute(sql, params)   -> Result (has .rowcount / .lastrowid)
    fetch_all(sql, params) -> list[asyncpg.Record]
    fetch_one(sql, params) -> asyncpg.Record | None
    executemany(sql, seq)  -> Result
    close_db()             -> closes the pool
    run_migrations()       -> applies numbered SQL migrations in order

Why a wrapper instead of handing out a raw asyncpg connection: asyncpg's API
differs from aiosqlite's in three ways that appear in ~100 inherited call
sites. It takes `*args` rather than a params tuple, it uses `$1` placeholders
rather than `?`, and it has no cursor object, so there is no `.rowcount`,
no `.lastrowid`, and no `async with conn.execute(...)`. Adapting that shape
here is not dialect translation: the SQL itself is Postgres, written as
Postgres. It is one dialect with one driver, behind the calling convention
the rest of the codebase already uses.
"""

from __future__ import annotations

import logging
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Iterable, Sequence

import asyncpg

logger = logging.getLogger(__name__)

_pool: asyncpg.Pool | None = None
_db: Database | None = None

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_NAME_RE = re.compile(r"^(\d{3,})_(?!rollback)([A-Za-z0-9_\-]+)\.sql$")


def dsn() -> str:
    """Connection string. DATABASE_URL wins; otherwise assemble from parts."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if url:
        return url
    host = os.environ.get("PGHOST", "127.0.0.1")
    port = os.environ.get("PGPORT", "5432")
    user = os.environ.get("PGUSER", "agd")
    password = os.environ.get("PGPASSWORD", "")
    database = os.environ.get("PGDATABASE", "agd")
    auth = f"{user}:{password}" if password else user
    return f"postgresql://{auth}@{host}:{port}/{database}"


# ── Placeholder conversion ──────────────────────────────────────────────────
#
# Inherited SQL uses `?`. asyncpg only understands `$1`, `$2`, ... The scan is
# literal-aware: a `?` inside a quoted string, a quoted identifier, a
# dollar-quoted block, or a comment is data, not a placeholder. Getting this
# wrong is silent corruption, so it is covered directly by tests.

_DOLLAR_TAG_RE = re.compile(r"\$[A-Za-z_]\w*\$|\$\$")


def convert_placeholders(sql: str) -> str:
    """Rewrite `?` placeholders to positional `$n`, skipping literals."""
    if "?" not in sql:
        return sql
    out: list[str] = []
    i, n, idx = 0, len(sql), 0
    while i < n:
        ch = sql[i]

        if ch == "'" or ch == '"':
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                if sql[i] == quote:
                    # Doubled quote is an escaped quote, not a terminator.
                    if i + 1 < n and sql[i + 1] == quote:
                        out.append(sql[i:i + 2])
                        i += 2
                        continue
                    out.append(sql[i])
                    i += 1
                    break
                out.append(sql[i])
                i += 1
            continue

        if ch == "$":
            m = _DOLLAR_TAG_RE.match(sql, i)
            if m:
                tag = m.group(0)
                close = sql.find(tag, m.end())
                stop = n if close == -1 else close + len(tag)
                out.append(sql[i:stop])
                i = stop
                continue

        if ch == "-" and sql.startswith("--", i):
            stop = sql.find("\n", i)
            stop = n if stop == -1 else stop
            out.append(sql[i:stop])
            i = stop
            continue

        if ch == "/" and sql.startswith("/*", i):
            stop = sql.find("*/", i)
            stop = n if stop == -1 else stop + 2
            out.append(sql[i:stop])
            i = stop
            continue

        if ch == "?":
            idx += 1
            out.append(f"${idx}")
            i += 1
            continue

        out.append(ch)
        i += 1
    return "".join(out)


_STATUS_RE = re.compile(r"(\d+)\s*$")
# A statement that returns rows. WITH matters: a CTE that ends in SELECT would
# otherwise be run as a write and silently yield no rows.
_READ_RE = re.compile(r"^\s*(SELECT|WITH|VALUES|TABLE|SHOW|EXPLAIN)\b", re.IGNORECASE)
_INSERT_RE = re.compile(r"^\s*INSERT\b", re.IGNORECASE)
_RETURNING_RE = re.compile(r"\bRETURNING\b", re.IGNORECASE)


class Result:
    """Cursor-shaped result for call sites written against aiosqlite.

    Supports `await db.execute(...)` reading `.rowcount` / `.lastrowid`, and
    `async with db.execute(...) as cur: await cur.fetchall()`.
    """

    def __init__(self, rows: list[asyncpg.Record], status: str = "", lastrowid: Any = None):
        self._rows = rows
        self.lastrowid = lastrowid
        m = _STATUS_RE.search(status or "")
        self.rowcount = int(m.group(1)) if m else len(rows)

    async def fetchall(self) -> list[asyncpg.Record]:
        return self._rows

    async def fetchone(self) -> asyncpg.Record | None:
        return self._rows[0] if self._rows else None

    async def close(self) -> None:
        """No-op. The rows are already materialised and the connection is
        back in the pool; call sites written against aiosqlite still call it."""
        return None

    async def __aenter__(self) -> Result:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    def __await__(self):
        async def _self() -> Result:
            return self
        return _self().__await__()


class _FixedConn:
    """Async CM yielding an already-acquired connection, so `_run` can treat
    pooled and transaction-bound handles the same way."""

    def __init__(self, conn: asyncpg.Connection):
        self._conn = conn

    async def __aenter__(self) -> asyncpg.Connection:
        return self._conn

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class Database:
    """Pool-backed handle exposing the calling convention the codebase uses.

    A handle is normally pool-backed: every statement borrows a connection and
    returns it. Inside `transaction()` the handle is pinned to one connection
    instead, which is what makes a multi-statement transaction possible at all.
    """

    def __init__(self, pool: asyncpg.Pool, conn: asyncpg.Connection | None = None):
        self.pool = pool
        self._conn = conn
        # Accepted and ignored: asyncpg Records already support both index and
        # key access, which is what row_factory was configured for.
        self.row_factory: Any = None

    def _acquire(self):
        """Borrow a connection, or reuse the pinned one inside a transaction."""
        if self._conn is not None:
            return _FixedConn(self._conn)
        return self.pool.acquire()

    async def _run(self, sql: str, params: Sequence[Any] | None) -> Result:
        query = convert_placeholders(sql)
        args = tuple(params or ())
        async with self._acquire() as conn:
            if _READ_RE.match(query) or _RETURNING_RE.search(query):
                rows = await conn.fetch(query, *args)
                return Result(list(rows), status="", lastrowid=None)

            if _INSERT_RE.match(query):
                # No lastrowid in asyncpg. Ask for the generated id, and fall
                # back when the table has no `id` column. A rejected statement
                # never inserts, so the retry cannot double-write.
                # The probe runs under a savepoint: a failed statement would
                # otherwise abort an enclosing transaction and take the
                # fallback down with it.
                try:
                    async with conn.transaction():
                        row = await conn.fetchrow(f"{query.rstrip().rstrip(';')} RETURNING id", *args)
                    status = "INSERT 0 1" if row else "INSERT 0 0"
                    return Result([], status=status, lastrowid=row["id"] if row else None)
                except (asyncpg.UndefinedColumnError, asyncpg.PostgresSyntaxError):
                    pass

            status = await conn.execute(query, *args)
            return Result([], status=status, lastrowid=None)

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> Result:
        """Awaitable and usable as an async context manager, like aiosqlite."""
        return _Deferred(self._run(sql, params))

    async def executemany(self, sql: str, seq: Iterable[Sequence[Any]]) -> Result:
        query = convert_placeholders(sql)
        rows = [tuple(r) for r in seq]
        async with self._acquire() as conn:
            await conn.executemany(query, rows)
        return Result([], status=f"EXECUTEMANY {len(rows)}")

    async def executescript(self, sql: str) -> None:
        """Run a multi-statement script. Postgres takes these directly."""
        async with self._acquire() as conn:
            await conn.execute(sql)

    async def fetch(self, sql: str, params: Sequence[Any] | None = None) -> list[asyncpg.Record]:
        return (await self._run(sql, params))._rows

    async def commit(self) -> None:
        """No-op. Statements autocommit outside an explicit transaction."""
        return None

    async def close(self) -> None:
        await self.pool.close()

    @asynccontextmanager
    async def transaction(self):
        """Run a block atomically on a single connection.

        Necessary rather than convenient: `execute("BEGIN")` on a pooled handle
        opens a transaction on a connection that is handed straight back, so
        the following statements run on arbitrary other connections and the
        BEGIN silently does nothing. Leaving the block raises to roll back;
        returning commits.

            async with db.transaction() as tx:
                await tx.execute(...)
        """
        if self._conn is not None:
            async with self._conn.transaction():
                yield self
            return
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                yield Database(self.pool, conn)


class _Deferred:
    """Lets `execute()` be both awaited and used as `async with`."""

    def __init__(self, coro):
        self._coro = coro
        self._result: Result | None = None

    def __await__(self):
        return self._coro.__await__()

    async def __aenter__(self) -> Result:
        self._result = await self._coro
        return self._result

    async def __aexit__(self, *exc: Any) -> bool:
        return False


async def get_db() -> Database:
    """Return (or lazily create) the singleton pool handle.

    `backend.database` owns schema setup and calls this; migrations run there
    so the upstream base tables exist before the numbered migrations layer on
    top of them.
    """
    global _pool, _db
    if _db is None:
        _pool = await asyncpg.create_pool(dsn(), min_size=1, max_size=10)
        _db = Database(_pool)
    return _db


async def close_db() -> None:
    global _pool, _db
    if _db is not None:
        await _db.close()
    _pool, _db = None, None


async def execute(sql: str, params: Sequence[Any] | None = None) -> Result:
    db = await get_db()
    return await db.execute(sql, params)


async def fetch_all(sql: str, params: Sequence[Any] | None = None) -> list[asyncpg.Record]:
    db = await get_db()
    return await db.fetch(sql, params)


async def fetch_one(sql: str, params: Sequence[Any] | None = None) -> asyncpg.Record | None:
    rows = await fetch_all(sql, params)
    return rows[0] if rows else None


async def executemany(sql: str, seq: Iterable[Sequence[Any]]) -> Result:
    db = await get_db()
    return await db.executemany(sql, seq)


# ── Migration runner ────────────────────────────────────────────────────────


async def _ensure_migrations_table(db: Database) -> None:
    await db.executescript(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version    TEXT PRIMARY KEY,
            name       TEXT NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


async def _applied_versions(db: Database) -> set[str]:
    return {row["version"] for row in await db.fetch("SELECT version FROM schema_migrations")}


async def _apply_sql_file(db: Database, path: Path) -> None:
    """Apply one migration file as a single script.

    Postgres runs multi-statement scripts directly and supports
    `ADD COLUMN IF NOT EXISTS`, so the SQLite-era statement splitter and its
    PRAGMA-based duplicate-column guard are both gone.
    """
    await db.executescript(path.read_text(encoding="utf-8"))


def _discover_migrations() -> list[tuple[str, str, Path]]:
    """Return `[(version, name, path), ...]` sorted by version.

    `NNN_name.sql` are forward migrations; `NNN_rollback.sql` are ignored here
    and kept alongside for manual rollback.
    """
    if not MIGRATIONS_DIR.exists():
        return []
    out: list[tuple[str, str, Path]] = []
    for path in sorted(MIGRATIONS_DIR.iterdir()):
        if path.suffix != ".sql":
            continue
        m = _MIGRATION_NAME_RE.match(path.name)
        if not m:
            continue
        out.append((m.group(1), m.group(2), path))
    return out


# Session advisory lock held while migrations run ("MIGR").
MIGRATION_LOCK_KEY = 0x4D494752


async def run_migrations(db: Database | None = None) -> list[str]:
    """Apply pending migrations in order. Idempotent.

    Runs under a Postgres advisory lock on one connection, so replicas that start
    together apply each migration once. A second caller waits, then finds nothing pending.
    Returns the versions applied during this call, empty if already current.
    """
    if db is None:
        db = await get_db()
    async with db._acquire() as conn:
        if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", MIGRATION_LOCK_KEY):
            logger.info("another process is running migrations, waiting for the lock")
            await conn.execute("SELECT pg_advisory_lock($1)", MIGRATION_LOCK_KEY)
        try:
            return await _apply_pending(Database(db.pool, conn))
        finally:
            try:
                await conn.execute("SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_KEY)
            except Exception:
                # Closing the session frees the lock.
                logger.warning("migration lock release failed, closing the connection", exc_info=True)
                conn.terminate()


async def _apply_pending(db: Database) -> list[str]:
    """Apply every migration not yet recorded. The caller holds the migration lock."""
    await _ensure_migrations_table(db)
    applied = await _applied_versions(db)

    just_applied: list[str] = []
    for version, name, path in _discover_migrations():
        if version in applied:
            continue
        start = time.perf_counter()
        # Postgres DDL is transactional, so a migration either lands whole
        # with its bookkeeping row or not at all.
        try:
            async with db.transaction() as tx:
                await _apply_sql_file(tx, path)
                await tx.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                    (version, name),
                )
        except Exception:
            logger.exception("migration %s_%s FAILED at %s", version, name, path)
            raise
        dur_ms = int((time.perf_counter() - start) * 1000)
        logger.info("migration %s_%s applied in %dms", version, name, dur_ms)
        just_applied.append(version)
    return just_applied
