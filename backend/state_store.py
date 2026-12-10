"""State stores: one Postgres table of rows per store, read through a process cache.

A store maps a key to a JSON value. Bound to Postgres, every mutation is a row
write in one transaction, the cache is updated after commit, and a version row
per store tells other processes to reload. Sync callers reach Postgres through
a bridge thread that owns an event loop and a small asyncpg pool.

Unbound (unit tests, a script without a database), a store reads and writes its
JSON file: every write under the process lock, through an atomic replace.

Spec: docs/specs/2026-11-24-state-stores-to-postgres.md
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Protocol

import asyncpg

logger = logging.getLogger(__name__)

# Held around every state mutation in this process, file or Postgres.
LOCK = threading.RLock()
# Returned by a mutate() callback to remove the row.
DELETE = object()

# Seconds a sync caller waits for Postgres.
CALL_TIMEOUT_SEC = 15.0
# Default seconds between version checks on read.
DEFAULT_SYNC_SEC = 2.0
# Seconds before the next version check after one failed.
SYNC_BACKOFF_SEC = 30.0
# Transaction advisory lock held while a JSON file is imported ("STIM").
IMPORT_LOCK_KEY = 0x5354494D

_TABLE_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")
_MISSING = object()


class StateStoreError(RuntimeError):
    """A state read or write did not reach Postgres."""


def _dump(value: Any) -> str:
    return json.dumps(value)


# ── Files ─────────────────────────────────────────────────────────────────────


def atomic_write_text(path: Path, text: str, mode: Optional[int] = None) -> None:
    """Replace `path` with `text`: temp file in the same directory, fsync, rename.

    The file keeps the mode it had; a new file gets `mode`, or the umask default.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        keep = path.stat().st_mode & 0o777
    except OSError:
        keep = None
    tmp = str(path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None or keep is not None:
            os.chmod(tmp, mode if mode is not None else keep)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


def read_json(path: Path, default: Any, *, strict: bool = False) -> Any:
    """Parsed content of a JSON file. Missing reads as `default`; unreadable too unless `strict`."""
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        if strict:
            raise
        logger.warning("%s unreadable; treating as empty", path.name)
        return default


class FileAdapter(Protocol):
    """How a store reads and writes its JSON file while unbound."""

    def read(self) -> dict[str, Any]: ...

    def write(self, rows: dict[str, Any]) -> None: ...


class JsonObjectFile:
    """File adapter: a JSON object, one top-level key per row. `path` is resolved on every call."""

    def __init__(self, path: Callable[[], Path]):
        self._path = path

    def read(self, *, strict: bool = False) -> dict[str, Any]:
        data = read_json(self._path(), {}, strict=strict)
        if isinstance(data, dict):
            return data
        if strict:
            raise ValueError(f"{self._path().name} does not hold a JSON object")
        return {}

    def write(self, rows: dict[str, Any]) -> None:
        atomic_write_text(self._path(), json.dumps(rows, indent=2))


class JsonListFile:
    """File adapter: `{"<list_key>": [records]}`, one record per row keyed by its `id`."""

    def __init__(self, path: Callable[[], Path], list_key: str):
        self._path, self._list_key = path, list_key

    def read(self, *, strict: bool = False) -> dict[str, Any]:
        data = read_json(self._path(), {}, strict=strict)
        if not isinstance(data, dict):
            if strict:
                raise ValueError(f"{self._path().name} does not hold a JSON object")
            return {}
        items = data.get(self._list_key, [])
        items = items if isinstance(items, list) else []
        return {str(r["id"]): r for r in items if isinstance(r, dict) and "id" in r}

    def write(self, rows: dict[str, Any]) -> None:
        atomic_write_text(self._path(), json.dumps({self._list_key: list(rows.values())}, indent=2))


SEP = "/"


def flatten(doc: Any) -> dict[str, Any]:
    """`{outer: {inner: value}}` as rows keyed `outer/inner`."""
    rows: dict[str, Any] = {}
    for outer, inner in (doc if isinstance(doc, dict) else {}).items():
        for key, value in (inner if isinstance(inner, dict) else {}).items():
            rows[f"{outer}{SEP}{key}"] = value
    return rows


def nest(rows: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Rows keyed `outer/inner` as `{outer: {inner: value}}`. The outer part never holds the separator."""
    doc: dict[str, dict[str, Any]] = {}
    for key, value in rows.items():
        outer, _, inner = key.partition(SEP)
        doc.setdefault(outer, {})[inner] = value
    return doc


class NestedJsonFile:
    """File adapter: a JSON object of objects, one inner entry per row keyed `outer/inner`."""

    def __init__(self, path: Callable[[], Path]):
        self._file = JsonObjectFile(path)

    def read(self, *, strict: bool = False) -> dict[str, Any]:
        return flatten(self._file.read(strict=strict))

    def write(self, rows: dict[str, Any]) -> None:
        self._file.write(nest(rows))


# ── Bridge ────────────────────────────────────────────────────────────────────


class _Bridge:
    """A thread with its own event loop and asyncpg pool, so sync code can run a query and wait."""

    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._pool: Optional[asyncpg.Pool] = None
        self._dsn = ""

    def start(self, dsn: str) -> None:
        if self._thread is not None and self._thread.is_alive() and self._dsn == dsn and self._pool is not None:
            return
        self.stop()
        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, name="agd-state-store", daemon=True)
        thread.start()
        self._loop, self._thread, self._dsn = loop, thread, dsn

        async def _open() -> asyncpg.Pool:
            return await asyncpg.create_pool(dsn, min_size=1, max_size=2, timeout=10, command_timeout=10)

        try:
            self._pool = self._wait(_open())
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        loop, thread, pool = self._loop, self._thread, self._pool
        self._loop = self._thread = self._pool = None
        self._dsn = ""
        if loop is None:
            return
        if pool is not None and thread is not None and thread.is_alive():
            with contextlib.suppress(Exception):
                asyncio.run_coroutine_threadsafe(pool.close(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(5)
        with contextlib.suppress(Exception):
            loop.close()

    def _wait(self, coro: Any) -> Any:
        if self._loop is None or self._thread is None:
            raise StateStoreError("state store is not bound")
        if threading.current_thread() is self._thread:
            raise StateStoreError("state store called from its own bridge thread")
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(CALL_TIMEOUT_SEC)
        except concurrent.futures.TimeoutError as exc:
            fut.cancel()
            raise StateStoreError("state store timed out waiting for Postgres") from exc

    def run(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run `fn(conn, *args)` on a pooled connection and return its result. One retry on a lost connection."""

        async def _go() -> Any:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                return await fn(conn, *args)

        if self._pool is None:
            raise StateStoreError("state store is not bound")
        try:
            return self._wait(_go())
        except (asyncpg.PostgresConnectionError, asyncpg.InterfaceError, OSError):
            logger.warning("state store lost its Postgres connection, retrying once")
            return self._wait(_go())


_bridge = _Bridge()
_bound = False
_interval = DEFAULT_SYNC_SEC
_next_sync = 0.0
_last_sync_warning = 0.0
_STORES: list["RowStore"] = []
_IMPORTS: list["FileImport"] = []


# ── Postgres statements ───────────────────────────────────────────────────────

_BUMP = (
    "INSERT INTO state_versions (store, version) VALUES ($1, 1) "
    "ON CONFLICT (store) DO UPDATE SET version = state_versions.version + 1, updated_at = agd_now() "
    "RETURNING version"
)


def _upsert(table: str) -> str:
    return (
        f"INSERT INTO {table} (key, value_json) VALUES ($1, $2) "
        "ON CONFLICT (key) DO UPDATE SET value_json = EXCLUDED.value_json, updated_at = agd_now()"
    )


async def _pg_load(conn: asyncpg.Connection, name: str, table: str) -> tuple[dict[str, str], int]:
    async with conn.transaction(isolation="repeatable_read", readonly=True):
        rows = await conn.fetch(f"SELECT key, value_json FROM {table} ORDER BY pos, key")
        version = await conn.fetchval("SELECT version FROM state_versions WHERE store = $1", name)
    return {r["key"]: r["value_json"] for r in rows}, int(version or 0)


async def _pg_versions(conn: asyncpg.Connection) -> dict[str, int]:
    return {r["store"]: int(r["version"]) for r in await conn.fetch("SELECT store, version FROM state_versions")}


async def _write_change(conn: asyncpg.Connection, change: tuple) -> tuple[int, int]:
    """Apply one store's deletes, puts and order. Returns (new version, rows deleted)."""
    name, table, puts, deletes, order = change
    deleted = 0
    for key in sorted(deletes):
        status = await conn.execute(f"DELETE FROM {table} WHERE key = $1", key)
        deleted += int(status.rsplit(" ", 1)[-1])
    if puts:
        await conn.executemany(_upsert(table), sorted(puts.items()))
    for key in order or ():
        await conn.execute(
            f"UPDATE {table} SET pos = nextval(pg_get_serial_sequence('{table}', 'pos')) WHERE key = $1", key
        )
    return int(await conn.fetchval(_BUMP, name)), deleted


async def _pg_apply(conn: asyncpg.Connection, changes: list[tuple]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    async with conn.transaction():
        for change in sorted(changes, key=lambda c: c[0]):
            out[change[0]] = await _write_change(conn, change)
    return out


async def _pg_mutate(conn: asyncpg.Connection, name: str, table: str, key: str, fn: Callable[[Any], Any]) -> tuple:
    """Read one row under a row lock, hand it to `fn`, write what it returns. (text or DELETE or None, version)."""
    async with conn.transaction():
        text = await conn.fetchval(f"SELECT value_json FROM {table} WHERE key = $1 FOR UPDATE", key)
        new = fn(None if text is None else json.loads(text))
        if new is None:
            return None, None
        if new is DELETE:
            if text is None:
                return None, None
            await conn.execute(f"DELETE FROM {table} WHERE key = $1", key)
            return DELETE, int(await conn.fetchval(_BUMP, name))
        new_text = _dump(new)
        if new_text == text:
            return None, None
        await conn.execute(_upsert(table), key, new_text)
        return new_text, int(await conn.fetchval(_BUMP, name))


async def _pg_any_rows(conn: asyncpg.Connection, tables: list[str]) -> bool:
    for table in tables:
        if await conn.fetchval(f"SELECT EXISTS (SELECT 1 FROM {table})"):
            return True
    return False


async def _pg_import(conn: asyncpg.Connection, changes: list[tuple]) -> Optional[int]:
    """Insert a file's rows when every target table is still empty. Rows written, or None when skipped."""
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", IMPORT_LOCK_KEY)
        if await _pg_any_rows(conn, [c[1] for c in changes]):
            return None
        written = 0
        for name, table, puts, _deletes, _order in changes:
            # Row by row, so `pos` follows the file's order.
            for key, text in puts.items():
                await conn.execute(_upsert(table), key, text)
            written += len(puts)
            await conn.fetchval(_BUMP, name)
        return written


# ── Stores ────────────────────────────────────────────────────────────────────


@dataclass
class Change:
    """Rows to write in one store: upserts, deletes, and an optional new key order."""

    store: "RowStore"
    puts: dict[str, Any] = field(default_factory=dict)
    deletes: list[str] = field(default_factory=list)
    order: Optional[list[str]] = None

    def __bool__(self) -> bool:
        return bool(self.puts or self.deletes or self.order)


class RowStore:
    """One store: key to JSON value, row order kept."""

    def __init__(self, name: str, table: str, *, file: FileAdapter):
        if not _TABLE_RE.fullmatch(table):
            raise ValueError(f"bad table name {table!r}")
        self.name = name
        self.table = table
        self._file = file
        self._rows: dict[str, str] = {}
        self._version = 0
        self._loaded = False
        _STORES.append(self)

    def unregister(self) -> None:
        """Drop the store from the process registry (tests build throwaway stores)."""
        with contextlib.suppress(ValueError):
            _STORES.remove(self)

    # cache

    def _forget(self) -> None:
        self._rows, self._version, self._loaded = {}, 0, False

    def _reload(self) -> None:
        rows, version = _bridge.run(_pg_load, self.name, self.table)
        self._rows, self._version, self._loaded = rows, version, True

    def _texts(self) -> dict[str, str]:
        """The cached rows as JSON text. Loads on first use, checks versions on an interval."""
        _maybe_sync()
        if not self._loaded:
            with LOCK:
                if not self._loaded:
                    self._reload()
        return self._rows

    def _applied(self, puts: dict[str, str], deletes: Iterable[str], order: Optional[list[str]], version: int) -> None:
        """Fold a committed write into the cache. A version gap means another process wrote: reload."""
        if not self._loaded:
            return
        if version != self._version + 1:
            self._reload()
            return
        rows = dict(self._rows)
        for key in deletes:
            rows.pop(key, None)
        rows.update(puts)
        if order:
            moved = {k: rows[k] for k in order if k in rows}
            rows = {**{k: v for k, v in rows.items() if k not in moved}, **moved}
        self._rows, self._version = rows, version

    # reads

    def all(self) -> dict[str, Any]:
        """Every row, in order. The values are the caller's own copies."""
        if not _bound:
            return self._file.read()
        return {k: json.loads(t) for k, t in self._texts().items()}

    def get(self, key: str, default: Any = None) -> Any:
        if not _bound:
            return self._file.read().get(key, default)
        text = self._texts().get(key)
        return default if text is None else json.loads(text)

    def keys(self) -> list[str]:
        if not _bound:
            return list(self._file.read())
        return list(self._texts())

    def __contains__(self, key: object) -> bool:
        if not _bound:
            return key in self._file.read()
        return key in self._texts()

    def texts(self) -> dict[str, str]:
        """A snapshot of the rows as JSON text, for a later diff."""
        if not _bound:
            return {k: _dump(v) for k, v in self._file.read().items()}
        return dict(self._texts())

    # writes

    def put(self, key: str, value: Any) -> None:
        """Insert or replace one row."""
        apply([Change(self, puts={str(key): value})])

    def delete(self, key: str) -> bool:
        """Remove one row. True when it existed."""
        return bool(apply([Change(self, deletes=[str(key)])]).get(self.name))

    def mutate(self, key: str, fn: Callable[[Any], Any]) -> Any:
        """Read-modify-write of one row under a row lock.

        `fn` gets the current value (None when missing) and returns the new value,
        DELETE, or None to leave the row alone. It runs on the bridge thread and must
        not call a state store. Returns the value written, else None.
        """
        key = str(key)
        with LOCK:
            if not _bound:
                rows = self._file.read()
                new = fn(rows.get(key))
                if new is None:
                    return None
                if new is DELETE:
                    if key in rows:
                        del rows[key]
                        self._file.write(rows)
                    return None
                rows[key] = new
                self._file.write(rows)
                return new
            text, version = _bridge.run(_pg_mutate, self.name, self.table, key, fn)
            if version is None:
                return None
            if text is DELETE:
                self._applied({}, [key], None, version)
                return None
            self._applied({key: text}, [], None, version)
            return json.loads(text)

    def diff(self, new: dict[str, Any], base: Optional[dict[str, str]] = None) -> Change:
        """The writes that turn `base` (default: the current rows) into `new`."""
        cur = self.texts() if base is None else base
        new_texts = {str(k): _dump(v) for k, v in new.items()}
        puts = {k: new[k] if k in new else json.loads(t) for k, t in new_texts.items() if cur.get(k) != t}
        deletes = [k for k in cur if k not in new_texts]
        kept_new = [k for k in new_texts if k in cur]
        kept_cur = [k for k in cur if k in new_texts]
        return Change(self, puts, deletes, list(new_texts) if kept_new != kept_cur else None)

    def replace_all(self, new: dict[str, Any], base: Optional[dict[str, str]] = None) -> None:
        """Make the store hold `new`, writing only the rows that differ from `base`."""
        with LOCK:
            apply([self.diff(new, base)])


class StoreDoc(dict):
    """The rows of one store as a dict. `base` is their JSON text when loaded, for the diff at save."""

    base: Optional[dict[str, str]] = None


def load_doc(store: RowStore, rows: Optional[dict[str, Any]] = None) -> StoreDoc:
    """The store as a dict that remembers what it held, so save_doc() writes only what changed."""
    doc = StoreDoc(store.all() if rows is None else rows)
    doc.base = {k: _dump(v) for k, v in doc.items()}
    return doc


def save_doc(store: RowStore, rows: dict[str, Any]) -> None:
    """Write the rows that differ from what the caller loaded. A plain dict replaces the store."""
    store.replace_all(rows, getattr(rows, "base", None))
    if isinstance(rows, StoreDoc):
        rows.base = {str(k): _dump(v) for k, v in rows.items()}


def load_nested(store: RowStore) -> StoreDoc:
    """A store keyed `outer/inner` as `{outer: {inner: value}}`, remembering what it held."""
    rows = store.all()
    doc = StoreDoc(nest(rows))
    doc.base = {k: _dump(v) for k, v in rows.items()}
    return doc


def save_nested(store: RowStore, doc: dict[str, Any]) -> None:
    """Write the inner entries that differ from what the caller loaded."""
    rows = flatten(doc)
    store.replace_all(rows, getattr(doc, "base", None))
    if isinstance(doc, StoreDoc):
        doc.base = {k: _dump(v) for k, v in rows.items()}


def apply(changes: Iterable[Change]) -> dict[str, int]:
    """Write several changes together: one transaction in Postgres. Returns rows deleted per store."""
    todo = [c for c in changes if c]
    if not todo:
        return {}
    with LOCK:
        if not _bound:
            deleted: dict[str, int] = {}
            for c in todo:
                rows = c.store._file.read()
                gone = sum(1 for k in c.deletes if rows.pop(k, _MISSING) is not _MISSING)
                rows.update(c.puts)
                if c.order:
                    moved = {k: rows[k] for k in c.order if k in rows}
                    rows = {**{k: v for k, v in rows.items() if k not in moved}, **moved}
                c.store._file.write(rows)
                deleted[c.store.name] = deleted.get(c.store.name, 0) + gone
            return deleted
        merged = _merged(todo)
        payload = [
            (c.store.name, c.store.table, {str(k): _dump(v) for k, v in c.puts.items()}, list(c.deletes), c.order)
            for c in merged
        ]
        result = _bridge.run(_pg_apply, payload)
        for c, (name, _table, puts, deletes, order) in zip(merged, payload):
            c.store._applied(puts, deletes, order, result[name][0])
        return {name: res[1] for name, res in result.items()}


def _merged(changes: list[Change]) -> list[Change]:
    """One change per store, later entries winning."""
    by_store: dict[str, Change] = {}
    for c in changes:
        cur = by_store.get(c.store.name)
        if cur is None:
            by_store[c.store.name] = Change(c.store, dict(c.puts), list(c.deletes), c.order)
            continue
        for key in c.deletes:
            cur.puts.pop(key, None)
            if key not in cur.deletes:
                cur.deletes.append(key)
        cur.puts.update(c.puts)
        cur.order = c.order or cur.order
    return list(by_store.values())


# ── Binding ───────────────────────────────────────────────────────────────────


def is_bound() -> bool:
    return _bound


def bind(dsn: Optional[str] = None, *, sync_interval: Optional[float] = None) -> None:
    """Route every store at Postgres. Each cache loads on its first read."""
    global _bound, _interval, _next_sync
    from backend.db import dsn as _default_dsn

    with LOCK:
        _bridge.start(dsn or _default_dsn())
        for store in _STORES:
            store._forget()
        if sync_interval is not None:
            _interval = max(0.0, float(sync_interval))
        _next_sync = time.monotonic() + _interval
        _bound = True


def bind_if_database() -> bool:
    """For a helper process: bind when a database is configured and reachable, else stay on files."""
    if _bound:
        return True
    if not (os.environ.get("DATABASE_URL") or os.environ.get("PGHOST")):
        return False
    try:
        bind()
    except Exception as exc:
        logger.warning("state store not bound, reading JSON files instead: %s", type(exc).__name__)
        return False
    return True


def unbind() -> None:
    """Back to JSON files; caches dropped. The bridge thread stays for the next bind."""
    global _bound
    with LOCK:
        _bound = False
        for store in _STORES:
            store._forget()


def close() -> None:
    """Unbind and stop the bridge thread."""
    with LOCK:
        unbind()
        _bridge.stop()


def load_all() -> None:
    """Load every registered store now, so a missing table fails start-up."""
    for store in list(_STORES):
        store._texts()


def sync() -> None:
    """Check the version rows now and reload every store another process changed."""
    _maybe_sync(force=True)


def _maybe_sync(force: bool = False) -> None:
    global _next_sync, _last_sync_warning
    if not _bound:
        return
    now = time.monotonic()
    if not force and now < _next_sync:
        return
    with LOCK:
        if not _bound or (not force and time.monotonic() < _next_sync):
            return
        _next_sync = now + _interval
        try:
            versions = _bridge.run(_pg_versions)
            for store in list(_STORES):
                if store._loaded and versions.get(store.name, 0) != store._version:
                    store._reload()
        except Exception as exc:
            if force:
                raise
            _next_sync = time.monotonic() + max(_interval, SYNC_BACKOFF_SEC)
            # Serve the last good copy; say so at most once a minute.
            if now - _last_sync_warning > 60:
                _last_sync_warning = now
                logger.warning("state store version check failed, serving cached rows: %s", type(exc).__name__)


# ── Import once ───────────────────────────────────────────────────────────────


@dataclass
class FileImport:
    """One JSON file (or directory of them) and the stores its content becomes."""

    name: str
    path: Callable[[], Path]
    stores: tuple[RowStore, ...]
    # Strict read: {store name: rows}. Raises on an unreadable file.
    read: Callable[[], dict[str, dict[str, Any]]]


def import_file(name: str, path: Callable[[], Path], store: RowStore) -> FileImport:
    """Register the import of a file that feeds one store, read through the store's own file adapter."""
    return register_import(FileImport(
        name=name, path=path, stores=(store,), read=lambda: {store.name: store._file.read(strict=True)}))


def register_import(imp: FileImport) -> FileImport:
    for i, known in enumerate(_IMPORTS):
        if known.name == imp.name:
            _IMPORTS[i] = imp
            return imp
    _IMPORTS.append(imp)
    return imp


def _archive_name(path: Path) -> Path:
    now = datetime.now(timezone.utc)
    target = path.with_name(f"{path.name}.imported-{now:%Y-%m-%d}")
    if target.exists():
        target = path.with_name(f"{path.name}.imported-{now:%Y-%m-%dT%H%M%SZ}")
    return target


def run_imports() -> dict[str, int]:
    """Boot step: a JSON file whose tables are all empty is imported in one transaction, then renamed.

    A file whose tables already hold rows is left alone and not read. An unreadable file or a
    failed insert raises and leaves the file in place. Returns rows imported per file.
    """
    if not _bound:
        raise StateStoreError("state store is not bound")
    done: dict[str, int] = {}
    for imp in list(_IMPORTS):
        path = imp.path()
        if not path.exists():
            continue
        tables = [s.table for s in imp.stores]
        with LOCK:
            if _bridge.run(_pg_any_rows, tables):
                logger.warning(
                    "%s exists but %s already holds rows; the file is not read. Rename or remove it.",
                    path, ", ".join(tables),
                )
                continue
            content = imp.read()
            changes = [
                (s.name, s.table, {str(k): _dump(v) for k, v in (content.get(s.name) or {}).items()}, [], None)
                for s in imp.stores
            ]
            written = _bridge.run(_pg_import, changes)
            for store in imp.stores:
                store._forget()
        if written is None:
            logger.warning("%s: another process imported first; the file is not read", path)
            continue
        target = _archive_name(path)
        try:
            os.replace(path, target)
            logger.info("imported %d row(s) from %s, file kept as %s", written, path, target.name)
        except OSError as exc:
            logger.error("imported %d row(s) from %s but could not rename it: %s", written, path, type(exc).__name__)
        done[imp.name] = written
    return done
