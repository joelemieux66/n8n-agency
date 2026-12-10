"""The state store layer: row writes, the process cache, version checks, import once (issue #30)."""

import asyncio
import json
import threading
from datetime import datetime, timezone

import pytest

from backend import state_store
from backend.state_store import DELETE, Change, FileImport, RowStore


class JsonFile:
    """A store's file adapter over one JSON object file."""

    def __init__(self, path):
        self.path = path

    def read(self):
        return state_store.read_json(self.path, {})

    def write(self, rows):
        state_store.atomic_write_text(self.path, json.dumps(rows, indent=2))


@pytest.fixture()
def make_store(tmp_path):
    made = []

    def _make(name="docker_hosts", table="docker_hosts", filename=None):
        store = RowStore(name, table, file=JsonFile(tmp_path / (filename or f"{name}.json")))
        made.append(store)
        return store

    yield _make
    for store in made:
        store.unregister()


@pytest.fixture()
def bound(test_db):
    state_store.bind()
    yield test_db
    state_store.unbind()


# ── files (unbound) ───────────────────────────────────────────────────────────


def test_unbound_store_reads_and_writes_its_file(make_store, tmp_path):
    store = make_store()
    assert not state_store.is_bound()
    assert store.all() == {}
    store.put("a", {"n": 1})
    store.put("b", {"n": 2})
    assert json.loads((tmp_path / "docker_hosts.json").read_text()) == {"a": {"n": 1}, "b": {"n": 2}}
    assert store.get("a") == {"n": 1}
    assert store.delete("a") is True
    assert store.delete("a") is False
    assert store.keys() == ["b"]


def test_unbound_write_is_an_atomic_replace(make_store, tmp_path):
    store = make_store()
    store.put("a", 1)
    store.put("b", 2)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["docker_hosts.json"]


def test_atomic_write_keeps_the_old_file_when_the_write_fails(tmp_path, monkeypatch):
    target = tmp_path / "x.json"
    target.write_text('{"old": true}')

    def boom(fd):
        raise OSError("disk full")

    monkeypatch.setattr(state_store.os, "fsync", boom)
    with pytest.raises(OSError):
        state_store.atomic_write_text(target, '{"new": true}')
    assert json.loads(target.read_text()) == {"old": True}
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]


def test_unbound_threads_writing_different_rows_all_survive(make_store):
    store = make_store()

    def work(i):
        for _ in range(5):
            store.mutate(f"k{i}", lambda cur: {"n": (cur or {}).get("n", 0) + 1})

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert store.all() == {f"k{i}": {"n": 5} for i in range(8)}


# ── Postgres (bound) ──────────────────────────────────────────────────────────


async def test_bound_rows_round_trip_and_keep_order(bound, make_store, tmp_path):
    store = make_store()
    store.put("b", {"n": 2})
    store.put("a", {"n": 1})
    store.put("b", {"n": 3})
    assert list(store.all().items()) == [("b", {"n": 3}), ("a", {"n": 1})]
    assert "a" in store and "zz" not in store
    assert not (tmp_path / "docker_hosts.json").exists()
    rows = await bound.fetch("SELECT key, value_json FROM docker_hosts ORDER BY pos")
    assert [(r["key"], json.loads(r["value_json"])) for r in rows] == [("b", {"n": 3}), ("a", {"n": 1})]
    assert store.delete("b") is True
    assert store.delete("b") is False
    assert store.keys() == ["a"]


async def test_read_values_are_copies(bound, make_store):
    store = make_store()
    store.put("a", {"tags": ["x"]})
    got = store.get("a")
    got["tags"].append("y")
    store.all()["a"]["tags"].append("z")
    assert store.get("a") == {"tags": ["x"]}


async def test_mutate_is_a_row_level_read_modify_write(bound, make_store):
    store = make_store()
    store.put("a", {"n": 1})
    assert store.mutate("a", lambda cur: {**cur, "m": 2}) == {"n": 1, "m": 2}
    assert store.mutate("a", lambda cur: None) is None
    assert store.mutate("missing", lambda cur: None if cur is None else cur) is None
    assert store.get("a") == {"n": 1, "m": 2}
    assert store.mutate("a", lambda cur: DELETE) is None
    assert store.all() == {}


async def test_mutate_reads_the_row_another_process_wrote(bound, make_store):
    """A stale cache does not undo the other process's field."""
    ours, theirs = make_store(), make_store()
    ours.put("a", {"name": "one"})
    assert theirs.get("a") == {"name": "one"}
    ours.mutate("a", lambda cur: {**cur, "topology": {"mode": "queue"}})
    theirs.mutate("a", lambda cur: {**cur, "name": "two"})
    assert theirs.get("a") == {"name": "two", "topology": {"mode": "queue"}}


async def test_a_failing_callback_writes_nothing(bound, make_store):
    store = make_store()
    store.put("a", {"n": 1})

    def bad(cur):
        raise ValueError("no")

    with pytest.raises(ValueError):
        store.mutate("a", bad)
    assert store.get("a") == {"n": 1}


async def test_apply_is_one_transaction_across_stores(bound, make_store):
    hosts = make_store()
    ghost = make_store(name="ghost", table="no_such_table")
    with pytest.raises(Exception):
        state_store.apply([Change(hosts, puts={"a": 1}), Change(ghost, puts={"b": 2})])
    state_store.sync()
    assert hosts.all() == {}
    clusters = make_store(name="k8s_clusters", table="k8s_clusters")
    state_store.apply([Change(hosts, puts={"a": 1}), Change(clusters, puts={"b": 2}, deletes=["nope"])])
    assert hosts.all() == {"a": 1} and clusters.all() == {"b": 2}


async def test_replace_all_writes_only_the_rows_that_differ(bound, make_store):
    store = make_store()
    store.replace_all({"a": 1, "b": 2, "c": 3})
    change = store.diff({"a": 1, "b": 20, "d": 4})
    assert (change.puts, change.deletes, change.order) == ({"b": 20, "d": 4}, ["c"], None)
    store.replace_all({"a": 1, "b": 20, "d": 4})
    assert store.all() == {"a": 1, "b": 20, "d": 4}
    assert not store.diff({"a": 1, "b": 20, "d": 4})


async def test_replace_all_can_reorder(bound, make_store):
    store = make_store()
    store.replace_all({"a": 1, "b": 2, "c": 3})
    store.replace_all({"c": 3, "a": 1, "b": 2})
    assert store.keys() == ["c", "a", "b"]
    other = make_store()
    assert other.keys() == ["c", "a", "b"]


async def test_a_diff_against_the_loaded_snapshot_keeps_other_rows(bound, make_store):
    """Load, change one row, save: a row another writer changed in between is not reverted."""
    store = make_store()
    store.replace_all({"a": 1, "b": 2})
    base = store.texts()
    doc = store.all()
    store.put("b", 99)
    store.put("c", 3)
    doc["a"] = 10
    store.replace_all(doc, base)
    assert store.all() == {"a": 10, "b": 99, "c": 3}


async def test_concurrent_writes_to_different_rows_all_survive(bound, make_store):
    """Thirty transactions on separate connections, one row each: every row lands, the version counts them all."""
    store = make_store()

    async def write(i):
        async with bound.pool.acquire() as conn:
            await state_store._pg_apply(conn, [("docker_hosts", "docker_hosts", {f"k{i}": json.dumps(i)}, [], None)])

    await asyncio.gather(*(write(i) for i in range(30)))
    rows = await bound.fetch("SELECT key FROM docker_hosts")
    assert {r["key"] for r in rows} == {f"k{i}" for i in range(30)}
    version = await bound.fetch("SELECT version FROM state_versions WHERE store = 'docker_hosts'")
    assert version[0]["version"] == 30
    assert store.all() == {f"k{i}": i for i in range(30)}


async def test_threads_writing_different_rows_all_survive(bound, make_store):
    store = make_store()

    def work(i):
        store.put(f"k{i}", {"n": i})

    await asyncio.gather(*(asyncio.to_thread(work, i) for i in range(16)))
    got = store.all()
    assert len(got) == 16
    assert all(got[f"k{i}"] == {"n": i} for i in range(16))


async def test_two_caches_converge_through_the_version_row(bound, make_store):
    """Two store objects on one table stand in for two processes."""
    a, b = make_store(), make_store()
    assert a.all() == {} and b.all() == {}
    a.put("x", {"from": "a"})
    assert b.get("x") is None  # b has not looked yet
    state_store.sync()
    assert b.get("x") == {"from": "a"}
    b.put("y", {"from": "b"})
    b.delete("x")
    state_store.sync()
    assert a.all() == b.all() == {"y": {"from": "b"}}


async def test_a_read_checks_versions_once_the_interval_has_passed(bound, make_store):
    state_store.bind(sync_interval=0)
    try:
        a, b = make_store(), make_store()
        assert b.all() == {}
        a.put("x", 1)
        assert b.all() == {"x": 1}
    finally:
        state_store.bind(sync_interval=state_store.DEFAULT_SYNC_SEC)


async def test_a_write_after_a_missed_change_reloads_the_cache(bound, make_store):
    a, b = make_store(), make_store()
    assert a.all() == {} and b.all() == {}
    a.put("x", 1)
    b.put("y", 2)
    assert b.all() == {"x": 1, "y": 2}


async def test_failed_version_check_serves_the_cached_rows(bound, make_store, monkeypatch):
    store = make_store()
    store.put("a", 1)
    assert store.get("a") == 1

    def down(fn, *args):
        raise OSError("no route")

    monkeypatch.setattr(state_store._bridge, "run", down)
    monkeypatch.setattr(state_store, "_next_sync", 0.0)
    assert store.get("a") == 1
    # The next check waits out the back-off instead of stalling every read.
    assert state_store._next_sync - state_store.time.monotonic() > state_store.SYNC_BACKOFF_SEC - 5


def test_a_helper_process_without_a_database_stays_on_files(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("PGHOST", raising=False)
    assert state_store.bind_if_database() is False
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:9/none")
    assert state_store.bind_if_database() is False
    assert not state_store.is_bound()


async def test_a_helper_process_with_a_database_binds(pg_schema, make_store):
    assert state_store.bind_if_database() is True
    try:
        assert state_store.is_bound()
        assert make_store().get("nothing-here") is None
    finally:
        state_store.unbind()


# ── import once ───────────────────────────────────────────────────────────────


@pytest.fixture()
def host_import(make_store, tmp_path):
    store = make_store()
    path = tmp_path / "docker_hosts.json"
    imp = FileImport(
        name="test-docker-hosts", path=lambda: path, stores=(store,),
        read=lambda: {"docker_hosts": state_store.read_json(path, {}, strict=True)},
    )
    saved = list(state_store._IMPORTS)
    state_store._IMPORTS[:] = [imp]
    yield store, path
    state_store._IMPORTS[:] = saved


async def test_import_moves_the_file_into_the_table_once(bound, host_import, tmp_path):
    store, path = host_import
    path.write_text(json.dumps({"b": {"n": 2}, "a": {"n": 1}}))
    assert state_store.run_imports() == {"test-docker-hosts": 2}
    assert list(store.all().items()) == [("b", {"n": 2}), ("a", {"n": 1})]
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("docker_hosts")] == [
        f"docker_hosts.json.imported-{stamp}"
    ]
    assert state_store.run_imports() == {}
    assert store.keys() == ["b", "a"]


async def test_import_leaves_a_file_alone_when_the_table_has_rows(bound, host_import, caplog):
    store, path = host_import
    store.put("live", {"n": 9})
    path.write_text(json.dumps({"old": {"n": 1}}))
    with caplog.at_level("WARNING"):
        assert state_store.run_imports() == {}
    assert path.exists()
    assert store.all() == {"live": {"n": 9}}
    assert "already holds rows" in caplog.text


async def test_unreadable_file_fails_the_import_and_stays_in_place(bound, host_import):
    store, path = host_import
    path.write_text("{not json")
    with pytest.raises(ValueError):
        state_store.run_imports()
    assert path.exists()
    assert store.all() == {}


async def test_empty_file_is_archived_too(bound, host_import):
    _store, path = host_import
    path.write_text("{}")
    assert state_store.run_imports() == {"test-docker-hosts": 0}
    assert not path.exists()


async def test_import_needs_a_bound_store(host_import):
    with pytest.raises(state_store.StateStoreError):
        state_store.run_imports()
