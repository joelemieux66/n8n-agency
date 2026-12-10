"""Database entry point.

Schema now lives in `backend/migrations/`, not here. `000_baseline.sql` holds
the Postgres port of the DDL that used to sit in `_init_tables` and `_migrate`
below; both are kept as no-ops so upstream edits to them surface as a merge
conflict to translate deliberately, rather than diverging in silence.

The connection itself belongs to `backend.db`, which owns the asyncpg pool.
This module stays the orchestrator (open, then migrate) and keeps the `_db`
module attribute, because the inherited test suite patches
`backend.database._db` in over a hundred places.
"""

from __future__ import annotations

import logging

from backend.db import Database, run_migrations
from backend.db import close_db as _close_pool
from backend.db import get_db as _get_pool

logger = logging.getLogger(__name__)

_db: Database | None = None

__all__ = ["get_db", "close_db", "_init_tables", "_migrate"]


async def get_db() -> Database:
    """Return the singleton handle, applying migrations on first use."""
    global _db
    if _db is None:
        db = await _get_pool()
        applied = await run_migrations(db)
        if applied:
            logger.info("applied migrations: %s", ", ".join(applied))
        _db = db
    return _db


async def close_db() -> None:
    global _db
    _db = None
    await _close_pool()


async def _init_tables(db: Database) -> None:
    """No-op. Base schema is `backend/migrations/000_baseline.sql`."""
    return None


async def _migrate(db: Database) -> None:
    """No-op. The additive ALTERs are folded into `000_baseline.sql`."""
    return None
