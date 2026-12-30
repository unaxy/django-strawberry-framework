"""Shared live-``/graphql/`` HTTP helpers for the fakeshop acceptance suites.

Single-sites the live-tier request contracts: JSON GraphQL posts, raw-body posts,
streamed GraphQL events, status-code assertions, parsed payload extraction, GraphQL-error rejection,
exact-data assertions, the verb-and-table reading of captured SQL, the pks a batched
lookup names, the post-lock re-reads a vendor adds to it, and the answer the configured
database gives Django's own queryset for a comparison a filter hands it unchanged. Superset signatures keep
simple callers terse while letting variable-driven and custom-client tests use the same
envelope.

The JSON path routes through the package's own
:class:`django_strawberry_framework.testing.TestClient`, so every live suite's
ordinary GraphQL post shares the one body-builder / decode path instead of
re-spelling the ``json.dumps`` + content-type + envelope-split boilerplate.
``post_graphql`` and ``assert_graphql_data`` return the raw ``HttpResponse``
(the client keeps it on ``Response.response``), so call sites read
``.status_code`` / ``.json()`` directly. ``post_graphql_raw`` deliberately stays
a raw ``client.post`` - its subject is the raw request envelope (hand-built or
malformed bodies), which ``TestClient`` exists to abstract away.
:class:`SchemaMount` is the holder-schema mount a module builds its schema for.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Coroutine, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from functools import wraps
from typing import TYPE_CHECKING, Protocol, TypeAlias

from django.apps import apps
from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.http.response import StreamingHttpResponse
from django.test import AsyncClient, Client, override_settings
from django.urls import URLPattern, path
from typing_extensions import TypeIs

from django_strawberry_framework import DjangoMutation
from django_strawberry_framework.testing import TestClient
from django_strawberry_framework.views import AsyncDjangoGraphQLView, DjangoGraphQLView

if TYPE_CHECKING:
    import strawberry
    from django.http import HttpRequest, HttpResponseBase
    from django.test.client import _MonkeyPatchedASGIResponse, _MonkeyPatchedWSGIResponse
    from django.test.utils import CaptureQueriesContext

#: A parsed GraphQL JSON object (response envelope, ``data``, or variables). Its members are
#: ``object``: read a nested member through :func:`json_at` / :func:`json_object` /
#: :func:`json_list`, which check each step's container kind.
JSONObject: TypeAlias = dict[str, object]
#: A JSON value a test writes as an expected literal (what a response decodes to). The
#: container arms are the read-only ``Sequence`` / ``Mapping`` so an expected value a test
#: builds first (``list[dict[str, str]]``) still matches: ``list`` / ``dict`` are invariant.
JSONValue: TypeAlias = (
    "str | int | float | bool | Sequence[JSONValue] | Mapping[str, JSONValue] | None"
)
#: ``json.loads`` typed as the ``object`` a decode returns; :func:`json_object` narrows it.
json_loads: Callable[[str | bytes], object] = json.loads
#: The ``errors`` envelope a located row deleted after authorization answers with.
CONFLICT_ERRORS = [
    {
        "field": "id",
        "messages": ["The row was changed or removed by a concurrent operation; retry."],
        "codes": ["conflict"],
    },
]


def _is_object_dict(value: object) -> TypeIs[dict[object, object]]:
    """Whether ``value`` is a ``dict``, its items typed ``object``."""
    return isinstance(value, dict)


def is_json_object(value: object) -> TypeIs[JSONObject]:
    """Whether ``value`` is a ``dict`` whose keys are all strings, as a decoded JSON object's are."""
    return _is_object_dict(value) and all(isinstance(key, str) for key in value)


def is_json_list(value: object) -> TypeIs[list[object]]:
    """Whether ``value`` is a ``list``, its items typed ``object``."""
    return isinstance(value, list)


def json_at(value: object, *path: str | int) -> object:
    """Return ``value[path[0]][path[1]]...``, failing the test when a step meets the wrong kind.

    A ``str`` step reads a JSON object member, an ``int`` step a JSON array item.
    """
    for key in path:
        if isinstance(key, str):
            assert is_json_object(value), (
                f"expected a JSON object to read {key!r} from, got {value!r}"
            )
            value = value[key]
        else:
            assert is_json_list(value), (
                f"expected a JSON array to read [{key}] from, got {value!r}"
            )
            value = value[key]
    return value


def order_free(value: object) -> object:
    """``value`` with every list sorted, for comparing payloads whose rows are unordered.

    ``Genre`` and ``Book`` declare no ``Meta.ordering``, so a surface with no
    ``orderBy`` serves its rows in whatever order the backend returns them: SQLite
    happens to return primary-key order, Postgres a hash join's. The served SET is
    the contract; a test whose surface is ordered asserts that order itself.
    """
    if is_json_object(value):
        return {key: order_free(item) for key, item in value.items()}
    if is_json_list(value):
        return sorted(
            (order_free(item) for item in value),
            key=lambda item: json.dumps(item, sort_keys=True),
        )
    return value


def lists_order_free(value: object, *fields: str) -> object:
    """``value`` with the lists ``fields`` answer sorted at every depth, all else as served."""
    if is_json_object(value):
        inner = {key: lists_order_free(item, *fields) for key, item in value.items()}
        return {
            key: sorted(item, key=lambda row: json.dumps(row, sort_keys=True))
            if key in fields and is_json_list(item)
            else item
            for key, item in inner.items()
        }
    if is_json_list(value):
        return [lists_order_free(item, *fields) for item in value]
    return value


def nested_order_free(data: object) -> JSONObject:
    """``data`` with every list beneath a root's rows sorted, for roots that order their rows."""
    return {root: [order_free(row) for row in json_list(data, root)] for root in json_object(data)}


def json_object(value: object, *path: str | int) -> JSONObject:
    """Return the JSON object ``json_at(value, *path)`` reaches, failing on any other kind."""
    found = json_at(value, *path)
    assert is_json_object(found), f"expected a JSON object at {path!r}, got {found!r}"
    return found


def json_list(value: object, *path: str | int) -> list[object]:
    """Return the JSON array ``json_at(value, *path)`` reaches, failing on any other kind."""
    found = json_at(value, *path)
    assert is_json_list(found), f"expected a JSON array at {path!r}, got {found!r}"
    return found


def json_str(value: object, *path: str | int) -> str:
    """Return the JSON string ``json_at(value, *path)`` reaches, failing on any other kind."""
    found = json_at(value, *path)
    assert isinstance(found, str), f"expected a JSON string at {path!r}, got {found!r}"
    return found


def json_optional_str(value: object, *path: str | int) -> str | None:
    """Return the JSON string or ``null`` ``json_at(value, *path)`` reaches, failing on any other kind."""
    found = json_at(value, *path)
    assert found is None or isinstance(found, str), (
        f"expected a JSON string or null at {path!r}, got {found!r}"
    )
    return found


def json_int(value: object, *path: str | int) -> int:
    """Return the JSON integer ``json_at(value, *path)`` reaches, failing on any other kind."""
    found = json_at(value, *path)
    assert isinstance(found, int), f"expected a JSON integer at {path!r}, got {found!r}"
    assert not isinstance(found, bool), f"expected a JSON integer at {path!r}, got {found!r}"
    return found


def json_bool(value: object, *path: str | int) -> bool:
    """Return the JSON boolean ``json_at(value, *path)`` reaches, failing on any other kind."""
    found = json_at(value, *path)
    assert isinstance(found, bool), f"expected a JSON boolean at {path!r}, got {found!r}"
    return found


def error_extension(error: object, key: str) -> object:
    """One wire error's ``extensions[key]``, ``None`` when either level is absent."""
    assert is_json_object(error), error
    extensions = error.get("extensions")
    return extensions.get(key) if is_json_object(extensions) else None


def database_answer(labels: Iterable[str]) -> list[str] | Exception:
    """Read ``labels`` in a savepoint: the labels the database returns, or what it raised.

    A filter that hands Django a value unchanged answers as the configured backend answers
    Django's own queryset for it, and backends differ (SQLite's driver cannot bind an
    integer past 64 bits and PostgreSQL compares it; PostgreSQL has no ``text ~ numeric``
    operator and SQLite matches the number's spelling). The savepoint keeps a refused
    statement from aborting the test's PostgreSQL transaction, so ask before posting.
    """
    try:
        with transaction.atomic():
            return list(labels)
    except (DatabaseError, OverflowError) as refusal:
        return refusal


def assert_database_answer(payload: JSONObject, field: str, answer: list[str] | Exception) -> None:
    """``payload`` answers ``field`` with ``answer``'s labels, or with its refusal's first line.

    The refusal is compared by its first line: PostgreSQL appends the statement it refused,
    which spells the package's query, not the one :func:`database_answer` asked.
    """
    if isinstance(answer, Exception):
        assert payload["data"] is None, payload
        assert len(json_list(payload, "errors")) == 1, payload
        assert json_at(payload, "errors", 0, "path") == [field], payload
        message = json_str(payload, "errors", 0, "message")
        assert message.splitlines()[0] == str(answer).splitlines()[0], payload
    else:
        assert payload == {"data": {field: [{"label": label} for label in answer]}}, payload


def saved_pk(pk: int | None) -> int:
    """Return a saved row's integer primary key (``Model.pk`` is ``None`` only before the first save)."""
    assert pk is not None, "expected a saved row"
    return pk


class DeleteAfterAuthorization(Protocol):
    """Arm a mutation class to delete its located row once authorization has run.

    The ``test_query/conftest.py::delete_after_authorization`` fixture's type: ``delete`` runs
    inside the armed class's ``check_permission``, after the mutation's own authorization.
    """

    def __call__(self, mutation: type[DjangoMutation], delete: Callable[[], object], /) -> None:
        """Wrap ``mutation.check_permission`` to run ``delete`` once it authorized."""
        ...


class RecordCompiledSql(Protocol):
    """Record the read statements compiled from now on, optionally only those naming ``table``.

    The ``test_query/conftest.py::record_compiled_sql`` fixture's type: the returned list
    grows by one statement each time the plain SELECT compiler runs one, in any thread.
    """

    def __call__(self, table: str = "", /) -> list[str]:
        """Start recording; every statement when ``table`` is empty."""
        ...


#: A token of a statement: a quoted literal, the quoted table a ``FROM`` / ``INTO`` /
#: ``UPDATE`` names (not a ``"t"."column"`` reference such as ``EXTRACT(YEAR FROM "t"."c")``
#: reads), another quoted identifier (skipped, so a parenthesis inside one counts for
#: nothing), or a parenthesis.
_STATEMENT_TABLE_TOKEN = re.compile(
    r"'(?:[^']|'')*'|\b(?:FROM|INTO|UPDATE)\s+\"([^\"]+)\"(?!\.)|\"(?:[^\"]|\"\")*\"|[()]",
)


def captured_sql(captured: CaptureQueriesContext) -> list[str]:
    """Return the SQL of every statement a ``CaptureQueriesContext`` captured, in order."""
    return [entry["sql"] for entry in captured.captured_queries]


@contextmanager
def completed_selects() -> Generator[list[str]]:
    """Record every SELECT the default connection completes inside the block.

    A statement strictness refuses never runs, yet ``CaptureQueriesContext`` lists it.
    """
    statements: list[str] = []

    def record(execute: Callable[..., object], sql: str, *args: object) -> object:
        result = execute(sql, *args)
        if sql.lstrip().upper().startswith("SELECT "):
            statements.append(sql)
        return result

    with connection.execute_wrapper(record):
        yield statements


def statement_table(sql: str) -> str:
    """Return the table a statement reads or writes at its top level, unquoted.

    ``SELECT ... FROM "t" INNER JOIN "u" ...`` and ``DELETE FROM "t"`` read as ``t``,
    ``INSERT INTO "t"`` and ``UPDATE "t"`` as ``t``: the first table named at the shallowest
    parenthesis depth, so a subquery or ``EXISTS`` table is not the statement's own while
    ``SELECT COUNT(*) FROM (SELECT ... FROM "t") subquery`` still reads as ``t``. ``""``
    for a statement naming none (``SAVEPOINT``, ``RELEASE``).
    """
    depth = 0
    found = ""
    found_depth = -1
    for match in _STATEMENT_TABLE_TOKEN.finditer(sql):
        token = match.group(0)
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif match.group(1) is not None and (found_depth < 0 or depth < found_depth):
            found, found_depth = match.group(1), depth
    return found


def table_reads(sqls: Iterable[str], *tables: str) -> dict[str, int]:
    """Count, for each of ``tables``, the statements whose top-level table it is.

    The per-table form of a statement count (test manual "Anatomy of a live test"): a
    row asserts ``table_reads(sql, "a", "b") == {"a": 1, "b": 2}``, never ``len(sql)``.
    """
    roots = [statement_table(sql) for sql in sqls]
    return {table: roots.count(table) for table in tables}


def statement_counts(sqls: Iterable[str]) -> dict[str, int]:
    """Count every statement under its own table, or under its verb when it names none.

    The every-statement form: a row asserting the whole mapping pins each table's reads
    and writes and that no other table was the subject of a statement (``SAVEPOINT`` /
    ``RELEASE`` statements count under their verb, so a write's transaction frame stays
    pinned too).
    """
    counts: dict[str, int] = {}
    for sql in sqls:
        key = statement_table(sql) or sql.split()[0]
        counts[key] = counts.get(key, 0) + 1
    return counts


def tables_named(sqls: Iterable[str], *tables: str) -> list[str]:
    """Return those of ``tables`` some statement names anywhere, a join or subquery included.

    The "nothing else ran" form: a row asserts ``tables_named(sql, "a", "b") == []`` for
    each table in play the request must not read.
    """
    statements = list(sqls)
    return [table for table in tables if any(f'"{table}"' in sql for sql in statements)]


def app_tables(*app_labels: str) -> tuple[str, ...]:
    """Return the table of every model of ``app_labels`` (every installed app when none).

    Auto-created many-to-many through tables included: the population a row asserting
    that a request read nothing hands ``tables_named``, so no table escapes the check.
    """
    configs = (
        [apps.get_app_config(label) for label in app_labels]
        if app_labels
        else list(apps.get_app_configs())
    )
    return tuple(
        model._meta.db_table
        for config in configs
        for model in config.get_models(include_auto_created=True)
    )


def statement_shapes(sqls: Sequence[str]) -> list[str]:
    """Return each statement's verb, with the quoted table it reads or writes at its top level.

    ``SELECT ... FROM "t" ...`` reads ``SELECT "t"``, ``INSERT INTO "t" ...`` ``INSERT "t"``,
    ``UPDATE "t" ...`` ``UPDATE "t"`` and ``DELETE FROM "t" ...`` ``DELETE "t"``
    (:func:`statement_table`); a statement naming no table reads as its first word
    (``SAVEPOINT``, ``RELEASE``, ``ROLLBACK``), so a row pins every statement's table and
    the order a write ran them in.
    """
    shapes: list[str] = []
    for sql in sqls:
        verb = sql.split()[0]
        table = statement_table(sql)
        shapes.append(f'{verb} "{table}"' if table else verb)
    return shapes


def batched_pk_lookup(sql: str, table: str) -> set[int]:
    """Return the pks one batched lookup restricts ``table``'s ``id`` to.

    Django 6 compiles a forward-FK prefetch to ``"t"."id" IN (1, 2)``. Django 5.2 builds it
    from ``TupleIn``, which a backend without tuple lookups (SQLite) spells
    ``("t"."id" = 1 OR "t"."id" = 2)``. Both are one statement naming every parent's pk, the
    shape a batched-not-per-row assertion pins; empty when neither form names the column.
    """
    column = re.escape(f'"{table}"."id"')
    flat = sql.replace("(", " ").replace(")", " ")
    in_list = re.search(rf"{column}\s+IN\s+([\d,\s]+)", flat)
    if in_list is not None:
        return {int(pk) for pk in in_list.group(1).replace(",", " ").split()}
    return {int(match.group(1)) for match in re.finditer(rf"{column} = (\d+)", flat)}


def post_lock_rereads(locked_reads_found: int) -> int:
    """Return the fresh visibility re-reads that ``locked_reads_found`` locked reads add.

    A write confirms each row its ``SELECT ... FOR UPDATE`` located (an update / delete
    target, or relation targets a batched lookup found) with one unlocked visibility read,
    where the backend takes row locks (``utils/write_transaction.py::rows_visible_after_lock``).
    SQLite takes none, so it runs none; a locked read that found no row adds none either.
    """
    return locked_reads_found if connection.features.has_select_for_update else 0


def post_lock_reread_shapes(table: str, locked_reads_found: int) -> list[str]:
    """Return the ``statement_shapes`` of ``post_lock_rereads``: one ``SELECT`` of ``table`` each."""
    return [f'SELECT "{table}"'] * post_lock_rereads(locked_reads_found)


def statement_shapes_after_last_delete(sqls: Sequence[str]) -> list[str]:
    """Return the ``statement_shapes`` of the statements after the last ``DELETE``.

    The statements a write ran after a stand-in concurrent delete
    (``test_query/conftest.py::delete_after_authorization``) of its located row.
    """
    last_delete = max(index for index, sql in enumerate(sqls) if sql.startswith("DELETE"))
    return statement_shapes(sqls[last_delete + 1 :])


def select_tables_after_last_delete(sqls: Sequence[str]) -> list[str]:
    """Return the quoted table each ``SELECT`` after the last ``DELETE`` reads first.

    ``SELECT ... FROM "t" ...`` reads ``"t"``, in statement order: which rows a write
    looked up after a stand-in concurrent delete of its located row, the existence probe
    of the located row included.
    """
    last_delete = max(index for index, sql in enumerate(sqls) if sql.startswith("DELETE"))
    return [
        sql.split(" FROM ", 1)[1].split()[0]
        for sql in sqls[last_delete + 1 :]
        if sql.startswith("SELECT")
    ]


#: ``getattr`` typed ``-> object``: reads a setting (django-stubs types every ``LazySettings``
#: attribute ``Any``), ``User.pk`` or a module attribute as a value the caller then checks.
read_attr: Callable[[object, str], object] = getattr


def middleware() -> list[str]:
    """Return the configured ``settings.MIDDLEWARE``, checked to be a list of dotted paths."""
    configured = read_attr(settings, "MIDDLEWARE")
    assert is_json_list(configured), configured
    entries = [entry for entry in configured if isinstance(entry, str)]
    assert len(entries) == len(configured), configured
    return entries


def middleware_without_debug_toolbar() -> list[str]:
    """Return ``settings.MIDDLEWARE`` minus its debug-toolbar entries."""
    return [entry for entry in middleware() if "debug_toolbar" not in entry]


async def drain_sse_stream(mount: str, document: str, received: bytearray) -> None:
    """Keep the body received even if the stream raises during iteration."""
    response = await AsyncClient().get(
        mount,
        {"query": document},
        headers={"Accept": "text/event-stream"},
    )
    assert response.status_code == 200, response
    assert isinstance(response, StreamingHttpResponse), response
    async for chunk in response:
        received.extend(chunk)


def sse_next_payloads(body: str) -> list[JSONObject]:
    """The JSON payload of every ``next`` event in a ``graphql-sse`` body."""
    payloads: list[JSONObject] = []
    for event in body.split("\r\n\r\n"):
        lines = event.split("\r\n")
        if lines[0] == "event: next":
            payloads.append(json_object(json_loads(lines[1].removeprefix("data: "))))
    return payloads


def response_json(response: _MonkeyPatchedWSGIResponse | _MonkeyPatchedASGIResponse) -> JSONObject:
    """Decode a live ``/graphql/`` response body as a JSON object."""
    return json_object(json_loads(response.content))


def post_graphql(
    query: str,
    *,
    client: Client | None = None,
    variables: Mapping[str, object] | None = None,
    url: str | None = None,
) -> _MonkeyPatchedWSGIResponse:
    """POST one GraphQL document through the shared package ``TestClient``.

    Routes through the package client's body-build + decode path;
    ``assert_no_errors`` is off here so error-expecting callers still read
    ``response.json()["errors"]`` (the shared assertion helpers below own the
    error policy). Returns the raw ``HttpResponse`` ``TestClient`` kept on
    ``Response.response``. The configured endpoint is used unless ``url`` supplies
    a one-call test mount.
    """
    result = TestClient(client=client).query(
        query,
        variables=variables,
        assert_no_errors=False,
        url=url,
    )
    return result.response


def post_graphql_raw(
    body: str | bytes,
    *,
    client: Client | None = None,
) -> _MonkeyPatchedWSGIResponse:
    """POST a raw JSON body to the live ``/graphql/`` endpoint.

    Deliberately a raw ``client.post`` (not ``TestClient``): the subject is the
    wire envelope itself - a hand-built or malformed body - which the client's
    body-builder would otherwise replace. This is the documented raw-envelope
    exemption (spec-043 Decision 11).
    """
    graphql_client = client or Client()
    return graphql_client.post(
        "/graphql/",
        data=body,
        content_type="application/json",
    )


def graphql_payload(
    query: str,
    *,
    client: Client | None = None,
    variables: Mapping[str, object] | None = None,
    url: str | None = None,
) -> JSONObject:
    """POST ``query`` to the configured or one-call ``url`` and return parsed JSON."""
    response = post_graphql(query, client=client, variables=variables, url=url)
    assert response.status_code == 200
    return response_json(response)


def assert_graphql_success(
    query: str,
    *,
    client: Client | None = None,
    variables: Mapping[str, object] | None = None,
    url: str | None = None,
) -> JSONObject:
    """POST ``query``, assert HTTP 200 and no GraphQL errors, then return ``data``."""
    payload = graphql_payload(query, client=client, variables=variables, url=url)
    assert "errors" not in payload, payload
    return json_object(payload, "data")


def assert_graphql_data(
    query: str,
    expected: Mapping[str, JSONValue],
    *,
    client: Client | None = None,
    variables: Mapping[str, object] | None = None,
    url: str | None = None,
) -> _MonkeyPatchedWSGIResponse:
    """POST ``query`` and assert a 200, no ``errors``, and exact ``data`` equality.

    Returns the response so callers can layer extra asserts (headers, query
    capture) on top of the shared preamble.
    """
    response = post_graphql(query, client=client, variables=variables, url=url)
    assert response.status_code == 200
    payload = response_json(response)
    assert "errors" not in payload, payload
    assert payload.get("data") == expected
    return response


def schema_view(
    schema_for: Callable[[], strawberry.Schema],
    **init_kwargs: object,
) -> Callable[..., HttpResponseBase]:
    """Mount ``DjangoGraphQLView`` over ``schema_for()``, called per request."""

    @wraps(DjangoGraphQLView.as_view())
    def view(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponseBase:
        built = DjangoGraphQLView.as_view(schema=schema_for(), **init_kwargs)
        return built(request, *args, **kwargs)

    return view


def async_schema_view(
    schema_for: Callable[[], strawberry.Schema],
    **init_kwargs: object,
) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    """The :func:`schema_view` twin over ``AsyncDjangoGraphQLView``."""

    @wraps(AsyncDjangoGraphQLView.as_view())
    async def view(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponseBase:
        built = AsyncDjangoGraphQLView.as_view(schema=schema_for(), **init_kwargs)
        return await built(request, *args, **kwargs)

    return view


class SchemaMount:
    """A test module's own GraphQL routes, serving whichever schema the test sets.

    ``SchemaMount(__name__, "graphql-x/", async_route="graphql-x-async/")`` builds a
    ``DjangoGraphQLView`` route and an ``AsyncDjangoGraphQLView`` route; the module
    publishes them as ``urlpatterns = _MOUNT.urlpatterns``. ``with
    _MOUNT.serving(schema):`` sets the schema and points ``ROOT_URLCONF`` (plus any
    other settings named) at the module; on exit it leaves the override, then clears
    the schema. A test may also assign ``schema`` directly.

    Each route is a :func:`schema_view` / :func:`async_schema_view`: a function decorated
    with ``functools.wraps`` of the class's own ``as_view()`` that builds
    ``View.as_view(schema=...)`` per request, the schema read at call time. The copy
    carries the boundary marker, the CSRF exemption and ``view_class``, which the debug
    toolbar reads to tag a GraphQL request, and an
    empty ``view_initkwargs``, so ``middleware/request_body.py::_package_view_instance``
    cannot build the class and declines the callback: the view built per request runs
    its own boundary and CSRF check. A real ``as_view(schema=...)`` callback would be
    recognized and moved to the chain-supplied ordering instead.
    """

    def __init__(
        self,
        module: str,
        route: str | None = None,
        *,
        async_route: str | None = None,
    ) -> None:
        """Build the sync route at ``route`` and the async one at ``async_route``, if named."""
        self.module = module
        self.route = route
        self.schema: strawberry.Schema | None = None
        self.urlpatterns: list[URLPattern] = []
        if route is not None:
            self.urlpatterns.append(path(route, schema_view(self._mounted)))
        if async_route is not None:
            self.urlpatterns.append(path(async_route, async_schema_view(self._mounted)))

    def _mounted(self) -> strawberry.Schema:
        schema = self.schema
        assert schema is not None, f"{self.module} posted to its mount with no schema set"
        return schema

    @contextmanager
    def serving(self, schema: strawberry.Schema, **extra: object) -> Generator[None, None, None]:
        """Serve ``schema`` with ``ROOT_URLCONF`` (and the ``extra`` settings) set for the block."""
        self.schema = schema
        try:
            with override_settings(ROOT_URLCONF=self.module, **extra):
                yield
        finally:
            self.schema = None

    def payload(
        self,
        schema: strawberry.Schema,
        query: str,
        variables: Mapping[str, object] | None = None,
    ) -> JSONObject:
        """POST ``query`` to the sync route while ``schema`` is served; return the parsed JSON."""
        with self.serving(schema):
            return graphql_payload(query, variables=variables, url=f"/{self.route}")
