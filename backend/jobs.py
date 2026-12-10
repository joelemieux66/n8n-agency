"""Leader-elected background loops.

One process holds a Postgres advisory lock on a pooled connection and runs the
job; the others retry the lock every RETRY_SEC. Every process reads state from
Postgres, so a restart or a second worker changes nothing a reader sees.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

RETRY_SEC = 30.0


class LeaderLoop:
    def __init__(self, name: str, lock_key: int, tick_sec: float, fn: Callable[[], Awaitable[None]]) -> None:
        self.name = name
        self.lock_key = lock_key
        self.tick_sec = tick_sec
        self.fn = fn
        self.leader = False
        self._lock_conn = None
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._wake = asyncio.Event()

    async def _try_lead(self) -> bool:
        from backend.database import get_db

        try:
            db = await get_db()
            conn = await db.pool.acquire()
            ok = await conn.fetchval("SELECT pg_try_advisory_lock($1)", self.lock_key)
            if ok:
                self._lock_conn = conn
                self.leader = True
                logger.info("%s: acquired the leader lock", self.name)
            else:
                await db.pool.release(conn)
        except Exception:
            logger.exception("%s: lock attempt failed", self.name)
        return self.leader

    async def _release(self) -> None:
        if self._lock_conn is None:
            return
        from backend.database import get_db

        try:
            await self._lock_conn.execute("SELECT pg_advisory_unlock($1)", self.lock_key)
            db = await get_db()
            await db.pool.release(self._lock_conn)
        except Exception:
            logger.debug("%s: lock release failed", self.name, exc_info=True)
        self._lock_conn = None
        self.leader = False

    def wake(self) -> None:
        self._wake.set()

    async def _run(self) -> None:
        while not self._stopping:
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
