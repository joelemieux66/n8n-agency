"""Short-TTL read cache for n8n API fan-out.

Every dashboard navigation used to hit the n8n API again for the same
workflow and execution lists (a single page load asked n8n for
`/api/v1/workflows?limit=250` several times). This cache sits between the
n8n client and n8n:

- Keys are per instance: instance id, a hash of the instance URL and API key,
  the n8n path and the sorted query params. The cache holds raw n8n data for
  one instance. Access control stays where it was: a route decides which
  instance(s) a caller may read *before* it reads, so a caller can only reach
  entries for instances it could already fetch live. A URL or key change
  produces a new key, so an edited instance never serves the old target's data.
- Fresh window: an entry younger than `fresh` seconds is returned as is.
- Stale window: an entry younger than `stale` seconds is returned at once and
  refreshed in the background (stale-while-revalidate). Nothing refreshes on
  a timer: n8n is only asked again when someone reads.
- Single flight: concurrent loads of one key share one n8n request.
- Only successful reads are stored. A failed load raises to the caller and
  leaves nothing behind.
- Writes invalidate: the n8n client's write helpers and an HTTP middleware
  (any successful non-GET API call, see `INVALIDATION_EXEMPT`) bump a
  generation counter and drop every entry. A load that started before the
  invalidation neither stores its result nor is joined by later reads.
- Reads that decide a write skip the cache: the client's list helpers take
  `fresh=True` (promote's target index, the error-handler install check,
  the errors sync, purging a workflow's executions, the assistant and
  fleet-agent tools).
- Callers get deep copies, so a route that decorates rows (e.g. `silent`,
  `active`) never mutates the cached value. A caller that only reads the value
  and builds its own rows from it (the client's list helpers) passes
  `shared=True` and gets the cached object with no copy.

The cache is in-process. The image runs one uvicorn worker; with more workers
each keeps its own cache and invalidation only reaches the worker that served
the write, which the short TTLs bound.

Set AGD_N8N_CACHE=off to disable it. A request carrying
`Cache-Control: no-cache` (the UI's Refresh buttons) bypasses it.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

# (fresh, stale) seconds per kind of read.
TTL_WORKFLOWS = (30.0, 120.0)
TTL_EXECUTIONS = (10.0, 30.0)
TTL_HEALTH = (15.0, 60.0)

# One fleet health entry per instance plus the workflow and execution reads, so a fleet of a
# thousand needs a few thousand. Entries are small (a health roll-up or one list page).
# AGD_N8N_CACHE_ENTRIES overrides.
def _max_entries(raw: Optional[str]) -> int:
    """AGD_N8N_CACHE_ENTRIES as an int of at least 64; unset or malformed is 4096 (never fails import)."""
    try:
        return max(64, int(raw or 4096))
    except ValueError:
        logger.warning("AGD_N8N_CACHE_ENTRIES=%r is not an integer; using 4096", raw)
        return 4096


MAX_ENTRIES = _max_entries(os.environ.get("AGD_N8N_CACHE_ENTRIES"))

# Non-GET API calls that do not change n8n data through Agency: the error sync
# that runs on every page view, and machine ingest (trace spans, agent hook
# events, n8n log-streaming events, LLM usage, messages, telemetry), which can
# arrive many times a second. Execution events from n8n make the executions
# list older than its 10 s TTL at most. Everything else invalidates
# (over-invalidating only costs a cache miss).
INVALIDATION_EXEMPT = (
    "/api/errors/sync",
    "/api/otel/v1/traces",
    "/api/agents/events",
    "/api/n8n/events/ingest/",
    "/api/llm-cost/ingest",
    "/api/messages/webhook",
    "/api/telemetry/",
)


@dataclass
class _Entry:
    at: float
    value: Any


_entries: dict[tuple, _Entry] = {}
_inflight: dict[tuple, asyncio.Task] = {}
_generation = 0

# Per request: bypass the cache (Cache-Control: no-cache), and the oldest
# cache age served, reported back as the X-AGD-Cache-Age response header.
_bypass: contextvars.ContextVar[bool] = contextvars.ContextVar("n8n_cache_bypass", default=False)
_age_holder: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("n8n_cache_age", default=None)


def _clock() -> float:
    return time.monotonic()


def enabled() -> bool:
    return os.environ.get("AGD_N8N_CACHE", "on").strip().lower() not in ("0", "off", "false", "no")


def fingerprint(url: str, api_key: str) -> str:
    """Short digest of the instance's target. Never logged; only used in keys."""
    return hashlib.sha256(f"{url}\0{api_key}".encode()).hexdigest()[:16]


def make_key(instance_id: str, url: str, api_key: str, op: str, params: Optional[dict] = None) -> tuple:
    items = tuple(sorted((str(k), str(v)) for k, v in (params or {}).items()))
    return (instance_id or "", fingerprint(url, api_key), op, items)


def _note_age(age: float) -> None:
    holder = _age_holder.get()
    if holder is not None:
        holder["age"] = max(holder.get("age") or 0.0, age)


def _store(key: tuple, value: Any) -> None:
    _entries[key] = _Entry(_clock(), value)
    if len(_entries) > MAX_ENTRIES:
        # Drop the oldest quarter; dict order is insertion order, refreshes re-insert.
        for k in sorted(_entries, key=lambda k: _entries[k].at)[: MAX_ENTRIES // 4]:
            _entries.pop(k, None)


def _load(key: tuple, loader: Callable[[], Awaitable[Any]], cacheable: Callable[[Any], bool]) -> asyncio.Task:
    """Start (or join) the single in-flight load for `key`."""
    task = _inflight.get(key)
    if task is not None:
        return task
    gen = _generation
    me: list[asyncio.Task] = []

    async def run() -> Any:
        try:
            value = await loader()
            if gen == _generation and cacheable(value):
                _store(key, value)
            return value
        finally:
            if me and _inflight.get(key) is me[0]:
                _inflight.pop(key, None)

    task = asyncio.ensure_future(run())
    me.append(task)
    _inflight[key] = task
    return task


def _background(task: asyncio.Task) -> None:
    def done(t: asyncio.Task) -> None:
        if not t.cancelled() and t.exception() is not None:
            logger.debug("n8n cache background refresh failed: %s", t.exception())

    task.add_done_callback(done)


async def cached(
    key: tuple,
    loader: Callable[[], Awaitable[Any]],
    ttl: tuple[float, float] = TTL_EXECUTIONS,
    cacheable: Callable[[Any], bool] = lambda v: True,
    *,
    shared: bool = False,
) -> Any:
    """Read through the cache. Returns a deep copy the caller may mutate.

    `shared=True` returns the cached object itself. The caller must not mutate
    it or pass it on.
    """

    def out(value: Any) -> Any:
        return value if shared else copy.deepcopy(value)

    if not enabled() or _bypass.get():
        task = _load(key, loader, cacheable)
        value = await asyncio.shield(task)
        _note_age(0.0)
        return out(value)
    fresh, stale = ttl
    entry = _entries.get(key)
    if entry is not None:
        age = _clock() - entry.at
        if age < fresh:
            _note_age(age)
            return out(entry.value)
        if age < stale:
            if key not in _inflight:
                _background(_load(key, loader, cacheable))
            _note_age(age)
            return out(entry.value)
    value = await asyncio.shield(_load(key, loader, cacheable))
    _note_age(0.0)
    return out(value)


def invalidate(reason: str = "") -> int:
    """Drop every entry and stop in-flight loads from storing. Returns the count dropped."""
    global _generation
    _generation += 1
    n = len(_entries)
    _entries.clear()
    # Loads already running finish for their own callers but are not joined by
    # reads that come after the write (and, by the generation check, not stored).
    _inflight.clear()
    if n:
        logger.debug("n8n cache invalidated (%s): %d entries", reason or "write", n)
    return n


def stats() -> dict:
    return {"entries": len(_entries), "inflight": len(_inflight), "generation": _generation, "enabled": enabled()}


def _reset_for_tests() -> None:
    global _generation
    _entries.clear()
    _inflight.clear()
    _generation = 0


# ── HTTP middleware hooks (wired in backend/main.py) ────────────────────────


def begin_request(cache_control: str) -> tuple[contextvars.Token, contextvars.Token, dict]:
    holder: dict = {"age": None}
    t1 = _bypass.set("no-cache" in (cache_control or "").lower())
    t2 = _age_holder.set(holder)
    return t1, t2, holder


def end_request(tokens: tuple[contextvars.Token, contextvars.Token, dict]) -> Optional[float]:
    t1, t2, holder = tokens
    _bypass.reset(t1)
    _age_holder.reset(t2)
    return holder.get("age")


def invalidates(method: str, path: str, status: int) -> bool:
    """Whether a finished request should drop the cache."""
    if method in ("GET", "HEAD", "OPTIONS") or not (200 <= status < 400):
        return False
    if not path.startswith("/api/"):
        return False
    return not any(path.startswith(p) for p in INVALIDATION_EXEMPT)
