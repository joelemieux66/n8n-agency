"""Statement dispatch in the Postgres compatibility layer.

A misrouted statement fails silently rather than loudly: a SELECT sent down the
write path returns zero rows while still reporting a plausible rowcount, so
callers see an empty result instead of an error. That happened once already
(a corrupted word-boundary in _READ_RE), which is why the classification is
pinned here rather than left to the driver.

These are pure-unit tests over the regexes and Result; the round trip against a
real database is in test_db_postgres.py.
"""

import pytest

from backend.db import _INSERT_RE, _READ_RE, _RETURNING_RE, Result

READS = [
    "SELECT 1",
    "  SELECT * FROM users",
    "select id from users",
    "SELECT\n  id\nFROM users",
    "WITH recent AS (SELECT 1) SELECT * FROM recent",
    "VALUES (1), (2)",
    "TABLE users",
    "SHOW search_path",
    "EXPLAIN SELECT 1",
]

WRITES = [
    "INSERT INTO users (id) VALUES ($1)",
    "UPDATE users SET role = $1",
    "DELETE FROM users",
    "TRUNCATE TABLE users RESTART IDENTITY",
    "CREATE TABLE t (id INT)",
    "ALTER TABLE users ADD COLUMN x TEXT",
    "DROP TABLE t",
]


@pytest.mark.parametrize("sql", READS)
def test_row_returning_statements_take_the_read_path(sql):
    assert _READ_RE.match(sql), f"would silently return no rows: {sql!r}"


@pytest.mark.parametrize("sql", WRITES)
def test_write_statements_do_not_take_the_read_path(sql):
    assert not _READ_RE.match(sql)


def test_read_keywords_need_a_word_boundary():
    """SELECTED / WITHOUT are not SELECT / WITH."""
    assert not _READ_RE.match("SELECTED_VALUE()")
    assert not _READ_RE.match("WITHOUT OIDS")


def test_returning_forces_the_read_path():
    """An INSERT ... RETURNING yields rows and must not be run as a write."""
    sql = "INSERT INTO users (id) VALUES ($1) RETURNING id"
    assert not _READ_RE.match(sql)
    assert _RETURNING_RE.search(sql)
    assert _INSERT_RE.match(sql)


def test_returning_is_matched_on_a_word_boundary():
    assert not _RETURNING_RE.search("INSERT INTO t (returningish) VALUES ($1)")


def test_insert_detection_ignores_leading_whitespace():
    assert _INSERT_RE.match("\n  insert into t values ($1)")


# -- Result -----------------------------------------------------------------


def test_rowcount_is_parsed_from_the_status_tag():
    assert Result([], status="UPDATE 3").rowcount == 3
    assert Result([], status="DELETE 0").rowcount == 0
    assert Result([], status="INSERT 0 1").rowcount == 1


def test_rowcount_falls_back_to_the_row_count_for_reads():
    assert Result([1, 2, 3], status="").rowcount == 3


def test_fetchone_returns_none_on_an_empty_result():
    async def check():
        assert await Result([]).fetchone() is None

    import asyncio

    asyncio.run(check())


def test_fetchone_returns_the_first_row():
    async def check():
        assert await Result(["a", "b"]).fetchone() == "a"

    import asyncio

    asyncio.run(check())
