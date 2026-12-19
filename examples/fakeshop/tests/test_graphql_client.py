"""Fakeshop's live-tier SQL readers name each captured statement's own table.

``graphql_client.py``'s ``statement_table`` and the readers built on it
(``table_reads``, ``tables_named``, ``statement_counts``, ``statement_shapes``) are the
instrument every ``test_query/`` statement count reads through, so a misread table
would let a count pass on the wrong statements. These rows pin each reading on the
SQL shapes Django compiles; no request runs, no database is read.
"""

import pytest
from graphql_client import (
    app_tables,
    statement_counts,
    statement_shapes,
    statement_table,
    table_reads,
    tables_named,
)


@pytest.mark.parametrize(
    ("sql", "table"),
    [
        pytest.param(
            'SELECT "a"."id" FROM "a" INNER JOIN "b" ON ("a"."b_id" = "b"."id")',
            "a",
            id="join",
        ),
        pytest.param(
            'SELECT "a"."id" FROM "a" WHERE "a"."id" IN (SELECT U0."id" FROM "b" U0)',
            "a",
            id="subquery-after",
        ),
        pytest.param(
            'SELECT (SELECT U0."id" FROM "b" U0 LIMIT 1) AS "x" FROM "a"',
            "a",
            id="subquery-before",
        ),
        pytest.param(
            'SELECT COUNT(*) FROM (SELECT "a"."id" AS "col1" FROM "a") subquery',
            "a",
            id="count-over-subquery",
        ),
        pytest.param(
            'SELECT COUNT(*) FROM (SELECT EXTRACT(YEAR FROM "b"."d") AS "y" FROM "a" '
            'INNER JOIN "b" ON ("a"."b_id" = "b"."id")) subquery',
            "a",
            id="column-after-from-in-a-function",
        ),
        pytest.param(
            'SELECT "a"."id" FROM "a" WHERE "a"."title" = \'x FROM "b"\'',
            "a",
            id="table-quoted-in-a-literal",
        ),
        pytest.param(
            'SELECT (SELECT U0."id" FROM "b" U0 LIMIT 1) AS "f(x", "a"."id" FROM "a"',
            "a",
            id="parenthesis-in-an-identifier",
        ),
        pytest.param('SELECT "a"."id" FROM "a" UNION SELECT "b"."id" FROM "b"', "a", id="union"),
        pytest.param(
            '(SELECT "a"."id" FROM "a") UNION (SELECT "b"."id" FROM "b")',
            "a",
            id="parenthesized-union",
        ),
        pytest.param('INSERT INTO "a" ("x") VALUES (%s) RETURNING "a"."id"', "a", id="insert"),
        pytest.param('UPDATE "a" SET "x" = %s WHERE "a"."id" = %s', "a", id="update"),
        pytest.param(
            'UPDATE "a" SET "x" = %s WHERE "a"."id" IN (SELECT U0."id" FROM "b" U0)',
            "a",
            id="update-over-subquery",
        ),
        pytest.param('DELETE FROM "a" WHERE "a"."id" IN (%s)', "a", id="delete"),
        pytest.param('SAVEPOINT "s1_x1"', "", id="savepoint"),
        pytest.param('RELEASE SAVEPOINT "s1_x1"', "", id="release"),
        pytest.param("BEGIN", "", id="begin"),
    ],
)
def test_statement_table_reads_the_table_at_the_statements_top_level(sql: str, table: str) -> None:
    """A statement's table is the one its own ``FROM`` / ``INTO`` / ``UPDATE`` names."""
    assert statement_table(sql) == table


def test_table_reads_counts_only_the_statements_each_table_is_the_root_of() -> None:
    """A table read only inside another table's statement counts for that table alone."""
    sql = [
        'SELECT "a"."id" FROM "a" WHERE "a"."id" IN (SELECT U0."id" FROM "b" U0)',
        'SELECT "b"."id" FROM "b"',
        'SELECT "b"."id" FROM "b"',
    ]

    assert table_reads(sql, "a", "b", "c") == {"a": 1, "b": 2, "c": 0}


@pytest.mark.parametrize(
    ("named", "expected"),
    [
        pytest.param(("library_book",), [], id="through-table-only"),
        pytest.param(("library_book_genres",), ["library_book_genres"], id="exact-name"),
        pytest.param(("library_genre", "library_shelf"), ["library_genre"], id="joined"),
    ],
)
def test_tables_named_matches_the_whole_quoted_name(
    named: tuple[str, ...],
    expected: list[str],
) -> None:
    """A table is named only by its whole quoted name, never as a prefix of a longer one."""
    sql = [
        (
            'SELECT "library_book_genres"."id" FROM "library_book_genres" '
            'INNER JOIN "library_genre" ON ("library_book_genres"."genre_id" = "library_genre"."id")'
        ),
    ]

    assert tables_named(sql, *named) == expected


def test_statement_counts_counts_every_statement_under_its_table_or_verb() -> None:
    """Each statement counts under its own table, a tableless one under its first word."""
    sql = [
        'SAVEPOINT "s1_x1"',
        'SELECT "a"."id" FROM "a"',
        'UPDATE "a" SET "x" = %s',
        'ROLLBACK TO SAVEPOINT "s1_x1"',
        'RELEASE SAVEPOINT "s1_x1"',
    ]

    assert statement_counts(sql) == {
        "SAVEPOINT": 1,
        "a": 2,
        "ROLLBACK": 1,
        "RELEASE": 1,
    }


def test_statement_shapes_gives_each_statement_its_verb_and_table() -> None:
    """Reads, writes and deletes carry their table; a transaction statement its verb alone."""
    sql = [
        'SAVEPOINT "s1_x1"',
        'SELECT "a"."id" FROM "a" INNER JOIN "b" ON ("a"."b_id" = "b"."id")',
        'INSERT INTO "b" ("x") VALUES (%s)',
        'UPDATE "a" SET "x" = %s',
        'DELETE FROM "b" WHERE "b"."id" = %s',
        'RELEASE SAVEPOINT "s1_x1"',
    ]

    assert statement_shapes(sql) == [
        "SAVEPOINT",
        'SELECT "a"',
        'INSERT "b"',
        'UPDATE "a"',
        'DELETE "b"',
        "RELEASE",
    ]


def test_app_tables_holds_an_apps_auto_created_through_tables() -> None:
    """``app_tables`` lists a many-to-many's through table beside its models' tables."""
    library = app_tables("library")

    assert {"library_book", "library_book_genres"} <= {*library}
    assert "products_item" not in library
    assert {*library, "products_item"} <= {*app_tables()}
