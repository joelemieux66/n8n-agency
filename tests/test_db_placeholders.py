"""Placeholder conversion: `?` -> `$n`, without touching literals.

A `?` inside a string literal, quoted identifier, dollar-quoted block, or
comment is data. Converting one of those silently corrupts the query and
shifts every later parameter, so each case is pinned here.
"""

from backend.db import convert_placeholders as conv


def test_no_placeholders_is_untouched():
    assert conv("SELECT 1") == "SELECT 1"


def test_single_and_multiple_are_numbered_in_order():
    assert conv("SELECT * FROM t WHERE a = ?") == "SELECT * FROM t WHERE a = $1"
    assert (
        conv("INSERT INTO t (a, b, c) VALUES (?, ?, ?)")
        == "INSERT INTO t (a, b, c) VALUES ($1, $2, $3)"
    )


def test_numbering_continues_across_clauses():
    assert (
        conv("UPDATE t SET a = ?, b = ? WHERE id = ? AND tenant = ?")
        == "UPDATE t SET a = $1, b = $2 WHERE id = $3 AND tenant = $4"
    )


def test_question_mark_inside_a_string_literal_is_data():
    assert conv("SELECT * FROM t WHERE msg = 'what?'") == "SELECT * FROM t WHERE msg = 'what?'"


def test_literal_question_mark_does_not_shift_later_numbering():
    got = conv("SELECT * FROM t WHERE msg = 'huh?' AND a = ? AND b = ?")
    assert got == "SELECT * FROM t WHERE msg = 'huh?' AND a = $1 AND b = $2"


def test_escaped_quote_inside_a_literal():
    got = conv("SELECT * FROM t WHERE s = 'it''s a ? really' AND a = ?")
    assert got == "SELECT * FROM t WHERE s = 'it''s a ? really' AND a = $1"


def test_question_mark_in_a_quoted_identifier():
    got = conv('SELECT "weird?col" FROM t WHERE a = ?')
    assert got == 'SELECT "weird?col" FROM t WHERE a = $1'


def test_question_mark_in_a_line_comment():
    got = conv("SELECT a  -- why? because\nFROM t WHERE b = ?")
    assert got == "SELECT a  -- why? because\nFROM t WHERE b = $1"


def test_question_mark_in_a_block_comment():
    got = conv("SELECT a /* huh? */ FROM t WHERE b = ?")
    assert got == "SELECT a /* huh? */ FROM t WHERE b = $1"


def test_dollar_quoted_block_is_left_alone():
    got = conv("SELECT $tag$ a ? b $tag$ , c FROM t WHERE d = ?")
    assert got == "SELECT $tag$ a ? b $tag$ , c FROM t WHERE d = $1"


def test_bare_dollar_quoted_block():
    got = conv("SELECT $$ ? $$ FROM t WHERE a = ?")
    assert got == "SELECT $$ ? $$ FROM t WHERE a = $1"


def test_json_operators_survive():
    got = conv("SELECT payload->>'k' FROM t WHERE payload->>'id' = ?")
    assert got == "SELECT payload->>'k' FROM t WHERE payload->>'id' = $1"


def test_already_converted_sql_is_untouched():
    sql = "SELECT * FROM t WHERE a = $1 AND b = $2"
    assert conv(sql) == sql


def test_realistic_insert_from_the_codebase():
    got = conv(
        "INSERT INTO audit_log (tenant_id, actor_type, actor_id, action, "
        "resource_type, resource_id, metadata_json) VALUES (?, 'user', ?, ?, ?, ?, ?)"
    )
    assert got.endswith("VALUES ($1, 'user', $2, $3, $4, $5, $6)")
