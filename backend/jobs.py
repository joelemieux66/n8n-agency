"""Leader-elected background loops.

One process holds a Postgres advisory lock and runs the job; the others retry
the lock every RETRY_SEC. Every process reads state from Postgres, so a restart
or a second worker changes nothing a reader sees.

The lock lives on a connection of its own, outside the app pool: a session lock
pins its connection for as long as it is held, and the pool (10 connections) is
for requests and ticks. A lock whose connection died (Postgres restart or
failover) is gone on the server, so leadership is dropped and taken again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

RETRY_SEC = 30.0
CONNECT_TIMEOUT_SEC = 10.0


class AdvisoryLock:
    """A session-level advisory lock held on its own connection."""

    def __init__(self, name: str, key: int) -> None:
        self.name = name
        self.key = key
        self._conn = None

    @property
    def held(self) -> bool:
        return self._conn is not None

    async def try_acquire(self) -> bool:
        """Take the lock if free. Never leaves a connection open unless it holds the lock."""
        if self._conn is not None:
            return True
        import asyncpg

        from backend.db import dsn

        conn = None
        try:
            conn = await asyncpg.connect(dsn(), timeout=CONNECT_TIMEOUT_SEC)
            if await conn.fetchval("SELECT pg_try_advisory_lock($1)", self.key):
                self._conn, conn = conn, None
                logger.info("%s: acquired the leader lock", self.name)
                return True
            return False
        except Exception:
            logger.exception("%s: lock attempt failed", self.name)
            return False
        finally:
            if conn is not None:
                await _close_quietly(conn)

    async def alive(self) -> bool:
        """Whether the lock is still held: its connection answers. Drops it when not."""
        if self._conn is None:
            return False
        try:
            if not self._conn.is_closed():
                await self._conn.fetchval("SELECT 1", timeout=CONNECT_TIMEOUT_SEC)
                return True
        except Exception:
            logger.warning("%s: the lock connection died; leadership dropped", self.name)
        conn, self._conn = self._conn, None
        await _close_quietly(conn)
        return False

    async def release(self) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            if not conn.is_closed():
                await conn.execute("SELECT pg_advisory_unlock($1)", self.key)
        except Exception:
            logger.debug("%s: lock release failed", self.name, exc_info=True)
        await _close_quietly(conn)


async def _close_quietly(conn) -> None:
    try:
        await conn.close(timeout=CONNECT_TIMEOUT_SEC)
    except Exception:
        conn.terminate()


class LeaderLoop:
    def __init__(self, name: str, lock_key: int, tick_sec: float, fn: Callable[[], Awaitable[None]]) -> None:
        self.name = name
        self.lock_key = lock_key
        self.tick_sec = tick_sec
        self.fn = fn
        self.leader = False
        self._lock = AdvisoryLock(name, lock_key)
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._wake = asyncio.Event()

    async def _try_lead(self) -> bool:
        self.leader = await self._lock.try_acquire()
        return self.leader

    async def _release(self) -> None:
        await self._lock.release()
        self.leader = False

    def wake(self) -> None:
        self._wake.set()

    async def _run(self) -> None:
        while not self._stopping:
            if self.leader and not await self._lock.alive():
                self.leader = False
            if not self.leader and not await self._try_lead():
                await self._sleep(RETRY_SEC)
                continue
            started = time.monotonic()
            try:
                await self.fn()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("%s: tick failed", self.name)
            # Ticks start tick_sec apart; a slow tick still leaves a pause before the next.
            await self._sleep(max(self.tick_sec - (time.monotonic() - started), min(self.tick_sec, 0.5)))

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
        self._wake.clear()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._run(), name=self.name)

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        await self._release()
