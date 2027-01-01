"""Script tests for ``scripts/load_chart.py`` and ``scripts/_time_split.py``, the load test's charts.

No number in the charts fails a run, so nothing else would notice them blaming the wrong part. The
subjects are scripts that no GraphQL request reaches, so no row can move to
``examples/fakeshop/test_query/``.
"""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from typing import TYPE_CHECKING

import pytest
from django.db import connection
from typing_extensions import Self

from scripts import _time_split, load_chart

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator

    from _typeshed import OptExcInfo
    from _typeshed.wsgi import StartResponse, WSGIEnvironment


@pytest.mark.parametrize(
    ("path", "part"),
    [
        ("/r/django_strawberry_framework/optimizer/plans.py", "our package: optimizer"),
        ("/r/django_strawberry_framework/schema.py", "our package: schema"),
        ("/v/site-packages/psycopg/cursor.py", "database"),
        ("/v/site-packages/strawberry/schema/schema.py", "Strawberry and graphql-core"),
        ("/v/site-packages/graphql/execution/execute.py", "Strawberry and graphql-core"),
        ("/v/site-packages/django/db/models/query.py", "Django's ORM"),
        ("/v/site-packages/django/http/request.py", "the rest of Django"),
        ("/home/django-strawberry-framework/examples/fakeshop/apps/a.py", "fakeshop's own code"),
        ("/usr/lib/python3.14/json/decoder.py", ""),
        ("/home/django-strawberry-framework/scripts/load_test.py", ""),
    ],
)
def test_code_belongs_to_a_part(path: str, part: str) -> None:
    """The checkout's own folder names count for nothing, and the standard library has no part."""
    assert _time_split.part_of(path) == part


def test_the_innermost_known_part_is_charged() -> None:
    """What a part calls in the standard library is that part's time."""

    def inner() -> str:
        return _time_split.running(sys._getframe())

    def outer() -> str:
        return inner()

    inner.__code__ = inner.__code__.replace(co_filename="/usr/lib/json/decoder.py")
    outer.__code__ = outer.__code__.replace(co_filename="/v/django/http/request.py")

    assert outer() == "the rest of Django"
    assert _time_split.running(None) == "other"


@pytest.fixture
def _switching() -> Generator[None]:
    """Put back the interval that the sampler shortens for its whole process."""
    before = sys.getswitchinterval()
    yield
    sys.setswitchinterval(before)


@pytest.mark.usefixtures("_switching")
def test_every_answer_says_how_long_it_took_and_what_ran() -> None:
    """The header is added to the server's own, and the body is left alone."""
    told: list[list[tuple[str, str]]] = []

    def server(_environ: WSGIEnvironment, start_response: StartResponse) -> list[bytes]:
        end = time.perf_counter() + 0.1
        while time.perf_counter() < end:
            pass
        _ = start_response("200 OK", [("A", "b")])
        return [b"body"]

    def start_response(
        _status: str,
        headers: list[tuple[str, str]],
        _exc_info: OptExcInfo | None = None,
        /,
    ) -> Callable[[bytes], object]:
        told.append(headers)
        return bytes

    timed = _time_split.with_time_split(server)

    assert [*timed({}, start_response)] == [b"body"]
    ((own, (name, value)),) = told
    split = load_chart._loads(value)
    assert (own, name) == (("A", "b"), _time_split.HEADER)
    assert split["seconds"] >= 0.1
    assert split["other"] > 3


def _split() -> load_chart.Split:
    """Two requests in 2 s: 0.6 s at their clients, 0.5 s in the server, half in the driver."""
    split = load_chart.Split(4, elapsed=2.0)
    samples = {
        "database": 4,
        "our package: optimizer": 1,
        "Django's ORM": 3,
        "our package: views": 0,
    }
    for _ in range(2):
        split.add(0.6, json.dumps({"seconds": 0.5, **samples}))
    split.database = {load_chart.QUERIES: 0.08}
    return split


def test_the_parts_add_up_to_the_request() -> None:
    """The queries take what PostgreSQL says; the rest of the driver's time is no one else's."""
    parts = _split().parts()

    assert dict(parts) == pytest.approx(
        {
            "Django's ORM": 0.1875,
            "our package: optimizer": 0.0625,
            "our package: views": 0.0,
            load_chart.QUERIES: 0.08,
            load_chart.EXCHANGE: 0.17,
            load_chart.OUTSIDE: 0.1,
        },
    )
    assert parts[0][0] == "Django's ORM"


def test_queries_longer_than_the_samples_say_leave_less_to_python() -> None:
    """The parts still add up when the samples missed some of the database's time."""
    split = _split()
    split.database = {load_chart.QUERIES: 0.4}
    parts = dict(split.parts())

    assert parts[load_chart.EXCHANGE] == 0
    assert parts["Django's ORM"] == pytest.approx(0.075)
    assert sum(parts.values()) == pytest.approx(0.6)


def test_a_chart_shows_the_slowest_parts_first() -> None:
    """GitHub draws the block, and the table under it holds what the bars leave out."""
    lines = load_chart.chart(_split()).split("\n")
    start = lines.index("```mermaid")

    assert lines[0] == "### Where a request's 600 ms go with 4 clients at once"
    assert lines[2].startswith("The slowest part is Django's ORM. The database takes 42% ")
    assert lines[start + 2] == "xychart-beta horizontal"
    assert lines[start + 3] == (
        '  x-axis ["Django\'s ORM", "database: the way there and back", '
        '"database: running queries", "our package: optimizer"]'
    )
    assert lines[start + 4].endswith(" 0 --> 187.5")
    assert lines[start + 5 : start + 9] == [
        "  bar [0, 0, 0, 62.5]",
        "  bar [0, 170.0, 80.0, 0]",
        "  bar [187.5, 0, 0, 0]",
        "```",
    ]
    assert "| Django's ORM | 187.5 | 31% |" in lines
    assert f"| {load_chart.OUTSIDE} | 100.0 | 17% |" in lines
    assert not [line for line in lines if line.startswith("| our package: views")]


def test_a_chart_says_what_it_left_out() -> None:
    """A chart of a part of the requests does not look complete."""
    split = _split()
    assert "lost or answered wrongly" not in load_chart.chart(split)

    split.missed = 3
    assert "3 requests were lost or answered wrongly." in load_chart.chart(split).split("\n")


def test_a_server_that_answered_nothing_gets_no_chart() -> None:
    """The load test judged the server already, so this must not fail the run in its place."""
    assert load_chart.chart(load_chart.Split(4)) == "No request was answered with 4 clients."


class _Cursor:
    """A cursor to which PostgreSQL always reports one query and two waits."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_error: object) -> None:
        """Close nothing."""

    def execute(self, query: str, labels: list[str]) -> None:
        """Check that each label stands beside the state it names."""
        filled = query.replace("%%", "%").replace("%s", "{}").format(*labels)
        assert f"wait_event_type = 'Lock' THEN {load_chart.ROW_WAIT} " in filled
        assert f"query ILIKE 'commit%' THEN {load_chart.COMMITS} " in filled
        assert f"ELSE {load_chart.QUERIES} END" in filled

    def __iter__(self) -> Iterator[tuple[str, int]]:
        """Return the connections by what they do."""
        return iter([(load_chart.QUERIES, 1), (load_chart.ROW_WAIT, 2)])


def test_the_database_is_watched_while_the_work_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """What comes back is an average, however often it was asked."""
    done: list[bool] = []

    def work() -> None:
        time.sleep(0.1)
        done.append(True)

    monkeypatch.setattr(type(connection), "cursor", _Cursor, raising=False)

    seen = load_chart.watch_database(work)

    assert done == [True]
    assert Counter(seen) == {load_chart.QUERIES: 1.0, load_chart.ROW_WAIT: 2.0}
