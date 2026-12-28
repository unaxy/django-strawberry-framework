"""Live GraphQL HTTP tests for the ``DjangoDebugExtension`` request-visible contract.

The ordinary opt-in HTTP cases use this module's probe URLconf. They build
schemas over the reloaded fakeshop apps and send requests through the package
``TestClient``. Database-backed catalog cases use the seed helpers
``seed_data`` or ``create_users``.
The default endpoint check uses the project URLconf.

Covered live here: happy-path SQL capture through the forced debug cursor, the
optimizer composition (the visibility-safe two-query prefetch shape as the
payload's demonstration surface), mutation capture including the generated
write's own ``BEGIN`` / ``COMMIT`` and the enclosing ``ATOMIC_REQUESTS``
interval that is not captured, the resolver-exception row, the
validation-versus-execution boundary, the no-SQL operation's two empty lists,
the off-by-default posture, the fail-closed ``settings.DEBUG`` gate in both
directions (spec-048 Decision 5: a bare class entry withholds and warns, a
malformed truthy ``DEBUG`` stays fail-closed, the acknowledgement factory
publishes), and the payload caps' end-to-end wiring (spec-048 Decision 6).
Fakeshop's shipped aggregate schema deliberately does NOT enable the
extension - asserted here against the project's real ``/graphql/`` - and the
probe URLconf is the established way to exercise an opt-in schema shape
without changing every acceptance response.

Because the suite runs with ``settings.DEBUG`` false - the extension's
fail-closed condition - every payload-expecting scenario here spells the
acknowledgement factory ``_acknowledged_debug`` rather than flipping the
setting, except the two rows that must read Django's own debug-cursor log or
the fail-closed gate: those drop the toolbar from ``MIDDLEWARE`` (the
``djdt`` URL namespace lives on the project URLconf the probe holder
replaces) and then flip ``DEBUG``. The bare CLASS entry's construction
default and per-operation freshness stay in ``tests/extensions/test_debug.py``;
what this tier owns of the bare entry is its REFUSAL.

Also live: the order-dependent rows - a masking extension listed before or after
debug, and a sibling's hook SQL inside or outside debug's capture interval - the
parse and validation early returns behind a raising sibling teardown (sync and
async, through this module's ``/graphql-async/`` mount), and a non-bool
acknowledgement refusing the operation instead of arming the disclosure.

Serializer/coordinator, merge-precedence, async-overlap, nested-reentrancy, the
slow-query threshold, the executemany log form, and the recovery path's
results-read count belong in ``tests/extensions/test_debug.py``.
"""

import contextlib
import gc
import logging
from collections.abc import Callable, Generator, Iterator, Sequence
from functools import wraps
from typing import TYPE_CHECKING, TypeAlias

import pytest
import strawberry
from apps.products import schema as products_schema
from apps.products.models import Category, Item
from apps.products.services import create_users, seed_data
from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.db import DEFAULT_DB_ALIAS, connection
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.test.utils import override_settings
from django.urls import path
from graphql_client import (
    JSONObject,
    is_json_object,
    json_at,
    json_list,
    json_object,
    json_str,
    middleware_without_debug_toolbar,
    read_attr,
    response_json,
    schema_view,
    table_reads,
)
from strawberry import relay
from strawberry.extensions import MaskErrors, SchemaExtension
from typing_extensions import override

from django_strawberry_framework import (
    DjangoOptimizerExtension,
    DjangoSchema,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.extensions import DjangoDebugExtension
from django_strawberry_framework.extensions import debug as debug_module
from django_strawberry_framework.testing import AsyncTestClient, Response, TestClient
from django_strawberry_framework.utils._narrowing import require_instance
from django_strawberry_framework.views import AsyncDjangoGraphQLView, DjangoGraphQLView

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse


def _rows(payload: JSONObject, key: str) -> list[JSONObject]:
    """The JSON objects listed under ``key``, each checked to be an object."""
    return [json_object(row) for row in json_list(payload, key)]


# One module-level URLconf activation covering every request-driving scenario,
# never per-test override_settings/clear_url_caches blocks.
pytestmark = pytest.mark.urls(__name__)

# ---------------------------------------------------------------------------
# Holder-pattern URLconf: ONE mutable schema holder behind one sync and one
# async view. A scenario swaps the held schema (debug-only, optimizer + debug,
# no-debug) rather than duplicating the plumbing. The third route serves a fixed
# plain ``strawberry.Schema``, for the refused acknowledgement.
# ---------------------------------------------------------------------------

_current: dict[str, object | None] = {"schema": None}

#: One ``extensions=[...]`` entry: an extension class or a zero-argument factory.
_ExtensionEntry: TypeAlias = type[SchemaExtension] | Callable[[], SchemaExtension]
#: The ``install_probe_schema`` fixture's installer.
_InstallProbeSchema: TypeAlias = Callable[[Sequence[_ExtensionEntry]], None]


@wraps(DjangoGraphQLView.as_view())
def _graphql_view(request: HttpRequest) -> HttpResponseBase:
    """Closure-bound view that reads ``_current['schema']`` per request."""
    schema = _current["schema"]
    assert schema is not None, "install_probe_schema must run before any /graphql/ request"
    return DjangoGraphQLView.as_view(schema=schema)(request)


@wraps(AsyncDjangoGraphQLView.as_view())
async def _async_graphql_view(request: HttpRequest) -> HttpResponseBase:
    """The async twin of ``_graphql_view``, over the same held schema."""
    schema = _current["schema"]
    assert schema is not None, "install_probe_schema must run before any /graphql-async/ request"
    return await AsyncDjangoGraphQLView.as_view(schema=schema)(request)


#: The package view over ``_REFUSED_PLAIN_SCHEMA``, a plain ``strawberry.Schema``.
_plain_graphql_view = schema_view(lambda: _REFUSED_PLAIN_SCHEMA)


urlpatterns = [
    path("graphql/", _graphql_view),
    path("graphql-async/", _async_graphql_view),
    path("graphql-plain/", _plain_graphql_view),
]

# The one module-local optimizer singleton, exposed as ``lambda: _optimizer``
# beside the debug factory - the canonical consumer shape (the shipped
# ``config/schema.py`` wiring): both entries are callables, and the two
# deliberately different lifetimes live in what they RETURN (a shared cached
# optimizer every time, a fresh uncached debug instance per operation).
_optimizer = DjangoOptimizerExtension()

# The live mutation wire contract (the ``test_products_api.py`` shape).
_CREATE_ITEM = (
    "mutation($d: ItemInput!) { createItem(data: $d) { "
    "node { name category { name } } errors { field messages } } }"
)

# spec-048 Decision 6's caps re-spelled as INDEPENDENT literals - never the
# production constants re-imported, so a silently widened cap fails this tier.
_EXCEPTION_MESSAGE_CAP = 4096
_TRUNCATION_MARKER = "... [truncated]"

# Wire keys re-spelled as independent literals: a rename in the
# serializer must fail every payload-expecting row here, not only a unit test.
_SQL_ROW_KEYS = {
    "vendor",
    "alias",
    "sql",
    "duration",
    "isSlow",
    "isSelect",
}
_EXCEPTION_ROW_KEYS = {"excType", "message", "stack"}


#: One acknowledged instance, for the entry spelling that resolves to the SAME
#: object every operation: a factory returning a singleton.
_SHARED_DEBUG = DjangoDebugExtension(allow_unsafe_production=True)


class _RaisingTeardown(SchemaExtension):
    """A sibling extension whose operation teardown raises.

    Listed FIRST so it tears down LAST - after an early return has already read
    the extension results - which sends the engine down its recovery path, where
    the results are read a second time.
    """

    @override
    def on_operation(self) -> Iterator[None]:
        yield
        raise RuntimeError("teardown boom")


class _RaisingCleanup(SchemaExtension):
    """A sibling whose operation cleanup raises however the operation ended."""

    @override
    def on_operation(self) -> Iterator[None]:
        try:
            yield
        finally:
            raise RuntimeError("cleanup boom")


def _refuse_operation() -> Iterator[None]:
    """Refuse the operation outright: raises before producing anything."""
    raise PermissionError("refused at operation start")


class _RefusingSetup(SchemaExtension):
    """A sibling whose ``on_operation`` refuses the operation before its yield."""

    @override
    def on_operation(self) -> Iterator[None]:
        yield from _refuse_operation()


#: Deeper than the default resource policy's ``max_depth`` of 20: refused by the
#: pre-parse scan, which raises from the resource policy's ``on_operation`` setup.
_TOO_DEEP_DOCUMENT = "{ " + "a { " * 24 + "b" + " }" * 24 + " }"


class _MarkerSQLExtension(SchemaExtension):
    """A sibling whose ``on_operation`` runs marker SQL on each side of its yield."""

    @override
    def on_operation(self) -> Iterator[None]:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 31")  # the setup marker
        yield
        with connection.cursor() as cursor:
            cursor.execute("SELECT 32")  # the teardown marker


def _construct(constructor: Callable[..., object], **kwargs: object) -> object:
    """Call ``constructor`` with keyword arguments its own annotations would refuse statically."""
    return constructor(**kwargs)


def _refused_acknowledgement() -> DjangoDebugExtension:
    """Build the extension with the string ``"false"`` a deployment reads out of an env var.

    The ``bool`` annotation refuses the string statically, so the class is called
    through an untyped callable: the hostile input is what is under test.
    """
    built = _construct(DjangoDebugExtension, allow_unsafe_production="false")
    return require_instance(built, DjangoDebugExtension)


#: What constructing the extension with the string ``"false"`` raises, in full.
_REFUSED_ACKNOWLEDGEMENT_MESSAGE = (
    "DjangoDebugExtension(allow_unsafe_production=...) must be a bool; got str 'false'. "
    "A truthy non-bool would arm the production disclosure, so it is refused rather "
    "than interpreted."
)


@strawberry.type
class _PlainQuery:
    """A standalone one-field surface for the plain-schema mount."""

    @strawberry.field
    def ok(self) -> str:
        return "ok"


#: A plain ``strawberry.Schema`` listing the misspelled acknowledgement: nothing
#: between upstream's extension resolution and the view turns the refusal into a
#: response, so the construction error reaches the caller.
_REFUSED_PLAIN_SCHEMA = strawberry.Schema(query=_PlainQuery, extensions=[_refused_acknowledgement])


def _acknowledged_debug() -> DjangoDebugExtension:
    """The documented acknowledgement spelling (spec-048 Decision 5), as ONE named factory.

    Written as a factory, never a pre-built instance: the engine builds it once
    per operation, so the fresh-per-operation contract every scenario below
    relies on is unchanged from the bare class entry. A named function rather
    than a repeated lambda so the extensions lists stay readable - it is still
    a factory entry, not an instance entry.
    """
    return DjangoDebugExtension(allow_unsafe_production=True)


@pytest.fixture
def install_probe_schema(
    _reload_project_schema_for_acceptance_tests: None,
) -> Iterator[_InstallProbeSchema]:
    """Return an installer that mounts a probe schema over the reloaded products types.

    Imported INSIDE the fixture body (never at module top) so the classes are
    the freshly-reloaded ones; the returned installer takes the ``extensions=``
    list verbatim and never sorts, normalizes, or deduplicates it - order is a
    tested contract. The probe ``Query`` adds the fields a shipped products field
    cannot stand in for: three execution errors (a resolver raise, a non-null
    completion error, and an over-cap exception message) and a resolver running a
    refused inner operation.
    """

    @strawberry.type
    class Query(products_schema.Query):
        @strawberry.field
        def boom(self) -> int:
            raise ZeroDivisionError("division by zero")

        @strawberry.field
        def broken_non_null(self) -> int:
            # basedpyright: deliberately ill-typed: proves a non-null completion error is an
            # execution row.
            return None  # pyright: ignore[reportReturnType]

        @strawberry.field
        def nested_refusal(self, info: strawberry.Info) -> int:
            # An inner operation the resource policy refuses before parsing,
            # run while this outer operation holds its own debug bracket.
            inner = info.schema.execute_sync(_TOO_DEEP_DOCUMENT)
            return len(inner.errors or [])

        @strawberry.field
        def huge_boom(self) -> int:
            # An exception message comfortably past the per-row character cap,
            # so a real operation proves the caps are wired into the payload.
            raise ValueError("x" * (_EXCEPTION_MESSAGE_CAP * 2))

    @strawberry.type
    class Mutation(products_schema.Mutation):
        """The products write surface, unchanged."""

    def _install(extensions: Sequence[_ExtensionEntry]) -> None:
        finalize_django_types()
        # DjangoSchema: the probe mounts the generated products write surface,
        # whose pipeline requires the completion-spanning transaction
        # (mutation atomicity).
        _current["schema"] = DjangoSchema(
            query=Query,
            mutation=Mutation,
            config=strawberry_config(),
            extensions=extensions,
        )

    yield _install
    _current["schema"] = None


@contextlib.contextmanager
def _atomic_requests_enabled() -> Generator[None, None, None]:
    """Turn on ``ATOMIC_REQUESTS`` for the request's own alias without replacing ``DATABASES``.

    The handler reads ``DATABASES[<alias>]["ATOMIC_REQUESTS"]``, not a project
    setting named ``ATOMIC_REQUESTS``. Replacing ``DATABASES`` wholesale fires
    Django's ``UserWarning`` (this suite treats warnings as errors). The per-alias
    dict is the same object the handler walks, so flipping the key in place is
    what the wrap actually reads; restored in ``finally``.

    Only the default alias, because that is the one the request under test
    writes to. Flipping every configured alias would have the handler open a
    transaction on each of them, and under ``FAKESHOP_SHARDED`` that is a second
    database this test case never declared - which pytest-django refuses, for a
    connection the subject has nothing to do with.
    """
    databases = read_attr(settings, "DATABASES")
    assert is_json_object(databases), databases
    config = databases[DEFAULT_DB_ALIAS]
    assert is_json_object(config), config
    prior = config.get("ATOMIC_REQUESTS", False)
    try:
        config["ATOMIC_REQUESTS"] = True
        yield
    finally:
        config["ATOMIC_REQUESTS"] = prior


def _grant_add_item_and_visible_category_gid() -> tuple[User, str]:
    """``view_item_1`` with ``add_item``, permission cache dropped, plus a visible category id."""
    user = User.objects.get(username="view_item_1")
    user.user_permissions.add(
        Permission.objects.get(codename="add_item", content_type__app_label="products"),
    )
    user = User.objects.get(pk=read_attr(user, "pk"))
    visible_category = Category.objects.filter(is_private=False).earliest("pk")
    category_gid = str(
        relay.GlobalID(type_name="products.category", node_id=str(visible_category.pk)),
    )
    return user, category_gid


def _debug(response: "Response[_MonkeyPatchedWSGIResponse]") -> JSONObject:
    """Validate and return the debug payload from an executed operation."""
    extensions = response.extensions or {}
    assert "debug" in extensions, extensions
    payload = json_object(extensions, "debug")
    assert set(payload) == {"sql", "exceptions"}  # both keys always present
    sql_rows = _rows(payload, "sql")
    assert [(set(row), type(row["duration"])) for row in sql_rows] == [
        (_SQL_ROW_KEYS, float) for _ in sql_rows
    ], sql_rows
    exception_rows = _rows(payload, "exceptions")
    assert [set(row) for row in exception_rows] == [_EXCEPTION_ROW_KEYS for _ in exception_rows], (
        exception_rows
    )
    return payload


# ---------------------------------------------------------------------------
# Scenario 1 - happy-path SQL capture: the forced debug cursor is the capture
# MECHANISM, while settings.DEBUG (plus the acknowledgement) is the GATE.
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_query_capture_uses_the_forced_debug_cursor_not_debug_query_logging(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """The bracket - not Django's ``DEBUG`` query logging - produces the captured rows.

    Run deliberately under ``settings.DEBUG`` false, through the
    acknowledgement factory ``_acknowledged_debug``: Django logs no queries of its own in
    that posture, so every row in the payload was produced by the extension's own
    ``force_debug_cursor`` bracket.

    The mechanism's DEBUG-independence is NOT the extension's gate. Under
    spec-048 Decision 5 the extension fails closed under ``settings.DEBUG``
    false unless the deployment acknowledges the disclosure - which is exactly
    why this scenario has to spell the acknowledgement to see a payload at all.
    """
    seed_data(1)
    assert read_attr(settings, "DEBUG") is False
    visible_category = Category.objects.filter(is_private=False).order_by("pk")[0]
    item = Item.objects.order_by("pk")[0]
    Item.objects.filter(pk=item.pk).update(
        name="DebugVisibleWidget",
        category=visible_category,
        is_private=False,
    )

    install_probe_schema([_acknowledged_debug])
    client = TestClient()
    res = client.query(
        "query { allItems(first: 1, orderBy: [{name: ASC}]) { edges { node { name } } } }",
    )
    assert res.data is not None
    expected = (
        Item.objects.filter(is_private=False, category__is_private=False).order_by("name")[0].name
    )
    assert res.data == {"allItems": {"edges": [{"node": {"name": expected}}]}}
    payload = _debug(res)
    select_rows = [row for row in _rows(payload, "sql") if row["isSelect"] is True]
    assert select_rows, payload["sql"]
    first_select = select_rows[0]
    assert first_select["vendor"] == connection.vendor
    assert first_select["alias"] == "default"
    assert "SELECT" in json_str(first_select, "sql").upper()
    assert "%s" not in json_str(first_select, "sql")
    assert isinstance(first_select["duration"], float)
    assert first_select["isSlow"] is False
    assert first_select["isSelect"] is True
    assert payload["exceptions"] == []


# ---------------------------------------------------------------------------
# Scenario 2 - optimizer composition: the payload demonstrates the planned
# visibility-safe two-query prefetch shape.
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_optimizer_composition_shows_the_two_query_prefetch_shape(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """The captured rows show one item slice + one category prefetch, never N+1.

    ``CategoryType`` defines a custom ``get_queryset`` visibility hook, so the
    optimizer deliberately downgrades the forward FK to a ``Prefetch`` - the
    semantic row assertions the existing live proof
    ``test_products_api.py::test_products_optimizer_merges_duplicate_root_field_nodes_over_http``
    already pins, re-read here through the debug payload instead of
    ``CaptureQueriesContext``. Run anonymously so no auth queries pollute the
    rows; the expected edge count derives from the equivalent post-cascade ORM
    query (API == ORM), robust across ``seed_data``'s fixed-seed privacy.
    """
    seed_data(2)
    visible_category = Category.objects.filter(is_private=False).order_by("pk")[0]
    item = Item.objects.order_by("pk")[0]
    Item.objects.filter(pk=item.pk).update(
        name="DebugPrefetchWidget",
        category=visible_category,
        is_private=False,
    )

    expected = [
        {"node": {"name": item.name, "category": {"name": item.category.name}}}
        for item in Item.objects.filter(is_private=False, category__is_private=False)
        .select_related("category")
        .order_by("name", "pk")
    ]
    install_probe_schema([lambda: _optimizer, _acknowledged_debug])
    client = TestClient()
    res = client.query(
        "query { allItems(orderBy: [{name: ASC}]) { edges { node { name category { name } } } } }",
    )
    assert res.data is not None
    assert expected
    assert res.data == {"allItems": {"edges": expected}}
    reported = [json_str(row, "sql") for row in _rows(_debug(res), "sql") if row["isSelect"]]
    assert table_reads(reported, "products_item", "products_category") == {
        "products_item": 1,
        "products_category": 1,
    }, reported
    select_statements = [statement.lower() for statement in reported]
    item_slices = [
        s for s in select_statements if s.partition(" from ")[2].startswith('"products_item" ')
    ]
    assert not any(
        'from "products_item"' in s and "products_category" in s and ("join" in s)
        for s in select_statements
    )
    assert '"products_item"."name"' in item_slices[0]


# ---------------------------------------------------------------------------
# Scenario 3 - mutation capture.
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_mutation_capture_includes_the_insert_row(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """The write path is captured like the read path - INSERT beside the pipeline SELECTs.

    ``transaction=True`` so pytest-django does not wrap the test in an outer
    atomic: the generated mutation's own completion-spanning transaction then
    emits real ``BEGIN`` / ``COMMIT`` inside the debug bracket. The permitted
    writer follows the ``test_client_api.py`` precedent: the NON-staff
    ``view_item_1`` user is granted only the explicit ``add_item`` codename
    (never the superuser short-circuit) and re-fetched to drop the stale
    permission cache; the required ``categoryId`` derives from a category the
    writer can SEE.
    """
    create_users(1)
    seed_data(1)
    user, category_gid = _grant_add_item_and_visible_category_gid()
    install_probe_schema([_acknowledged_debug])
    client = TestClient()

    with client.login(user):
        res = client.query(
            _CREATE_ITEM,
            variables={"d": {"name": "DebugWidget", "categoryId": category_gid}},
        )

    assert res.data is not None
    assert json_at(res.data, "createItem", "errors") == []
    assert json_at(res.data, "createItem", "node", "name") == "DebugWidget"
    rows = _rows(_debug(res), "sql")
    # Assert by statement prefix, never by position or raw total: pipeline
    # SELECTs and Django's own BEGIN / COMMIT accounting rows may interleave.
    insert_rows = [
        row for row in rows if json_str(row, "sql").upper().lstrip().startswith("INSERT")
    ]
    assert insert_rows, [row["sql"] for row in rows]
    assert all(row["isSelect"] is False for row in insert_rows)
    assert any(row["isSelect"] is True for row in rows)  # the pipeline SELECTs ride along
    begin_rows = [row for row in rows if json_str(row, "sql").upper().lstrip().startswith("BEGIN")]
    commit_rows = [
        row for row in rows if json_str(row, "sql").upper().lstrip().startswith("COMMIT")
    ]
    assert begin_rows, [row["sql"] for row in rows]
    assert commit_rows, [row["sql"] for row in rows]
    assert all(row["isSelect"] is False for row in begin_rows)


@pytest.mark.django_db(transaction=True)
def test_enclosing_atomic_requests_transaction_is_not_captured(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """``ATOMIC_REQUESTS`` BEGIN/COMMIT sit outside the hook; the write is a savepoint.

    The handler wraps the view in ``atomic()`` before GraphQL runs, so the
    request's ``BEGIN`` is logged (under ``DEBUG=True``) before the debug
    snapshot and its ``COMMIT`` after teardown. The generated mutation's
    nested ``atomic()`` is then a ``SAVEPOINT``. Toolbar middleware is dropped
    so ``DEBUG=True`` does not look up ``djdt`` routes the probe URLconf
    never mounted. ``ATOMIC_REQUESTS`` is flipped on the live alias dict:
    replacing ``DATABASES`` wholesale is a ``UserWarning``.
    """
    create_users(1)
    seed_data(1)
    user, category_gid = _grant_add_item_and_visible_category_gid()
    install_probe_schema([_acknowledged_debug])
    client = TestClient()

    with (
        override_settings(DEBUG=True, MIDDLEWARE=middleware_without_debug_toolbar()),
        _atomic_requests_enabled(),
        client.login(user),
    ):
        res = client.query(
            _CREATE_ITEM,
            variables={
                "d": {"name": "AtomicRequestsWidget", "categoryId": category_gid},
            },
        )

    assert res.data is not None
    assert json_at(res.data, "createItem", "errors") == []
    assert json_at(res.data, "createItem", "node", "name") == "AtomicRequestsWidget"
    rows = _rows(_debug(res), "sql")
    statements = [json_str(row, "sql").upper() for row in rows]
    assert any("SAVEPOINT" in statement for statement in statements), statements
    assert not any(statement.lstrip().startswith("BEGIN") for statement in statements), statements
    assert not any(statement.lstrip().startswith("COMMIT") for statement in statements), statements


# ---------------------------------------------------------------------------
# Scenario 4 - a resolver execution exception populates the second list.
# ---------------------------------------------------------------------------


def test_resolver_exception_produces_an_unmasked_exception_row(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    install_probe_schema([_acknowledged_debug])
    client = TestClient()

    res = client.query("query { boom }", assert_no_errors=False)

    assert res.errors  # the ordinary GraphQL error remains present
    payload = _debug(res)
    assert len(json_list(payload, "exceptions")) == 1
    row = json_object(payload, "exceptions", 0)
    assert row["excType"] == "<class 'ZeroDivisionError'>"
    assert row["message"] == "division by zero"
    assert "Traceback" in json_str(row, "stack")
    # The two lists are independent: sql exists (empty or not) beside the row.
    assert isinstance(payload["sql"], list)


# ---------------------------------------------------------------------------
# Scenario 5 - the validation-versus-execution error boundary.
# ---------------------------------------------------------------------------


def test_a_validation_error_publishes_no_debug_key(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """A document validation refuses never executes, so the response carries no ``debug`` key.

    The execution side of the boundary is
    ``test_a_non_null_completion_failure_publishes_one_exception_row``.
    """
    install_probe_schema([_acknowledged_debug])

    response = TestClient().query("{ definitelyNotAField }", assert_no_errors=False)

    assert response_json(response.response) == {
        "data": None,
        "errors": [
            {
                "message": "Cannot query field 'definitelyNotAField' on type 'Query'.",
                "locations": [{"line": 1, "column": 3}],
            },
        ],
    }


def test_a_non_null_completion_failure_publishes_one_exception_row(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """A non-null completion failure is an execution error: debug carries one exception row.

    The client reads the default error policy's masked message; the debug row
    carries graphql-core's own completion message.

    The validation side of the boundary is
    ``test_a_validation_error_publishes_no_debug_key``.
    """
    install_probe_schema([_acknowledged_debug])

    response = TestClient().query("{ brokenNonNull }", assert_no_errors=False)

    payload = response_json(response.response)
    correlation_id = json_str(payload, "errors", 0, "extensions", "correlationId")
    assert {key: value for key, value in payload.items() if key != "extensions"} == {
        "data": None,
        "errors": [
            {
                "message": "An unexpected error occurred.",
                "locations": [{"line": 1, "column": 3}],
                "path": ["brokenNonNull"],
                "extensions": {"correlationId": correlation_id},
            },
        ],
    }
    rows = json_list(_debug(response), "exceptions")
    assert len(rows) == 1
    assert "non-nullable" in json_str(rows, 0, "message").lower()


# ---------------------------------------------------------------------------
# Scenario 6 - a no-SQL operation carries both keys, both empty.
# ---------------------------------------------------------------------------


def test_no_sql_operation_carries_both_empty_lists(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    install_probe_schema([_acknowledged_debug])
    client = TestClient()

    res = client.query("query { __typename }")

    assert _debug(res) == {"sql": [], "exceptions": []}


# ---------------------------------------------------------------------------
# Scenario 7 - off by default.
# ---------------------------------------------------------------------------


def test_off_by_default_publishes_no_debug_key(install_probe_schema: _InstallProbeSchema) -> None:
    """Without any debug entry in ``extensions=``, no key appears and no envelope widens.

    Distinct from the spec-048 gate's withheld payload: there the extension IS
    listed and refuses; here it was never installed, so nothing runs at all.

    Asserted on the envelope keys: byte-identity with any fixed
    response is deliberately NOT this scenario's contract, because a Strawberry
    floor raise changes the response independently of the debug extension.
    """
    install_probe_schema([lambda: _optimizer])  # the otherwise-equivalent schema
    client = TestClient()

    res = client.query("query { __typename }")

    assert res.data == {"__typename": "Query"}
    assert "debug" not in (res.extensions or {})
    assert set(response_json(res.response)) == {"data"}  # no unrelated envelope widening


# ---------------------------------------------------------------------------
# spec-048 Decision 5 - the fail-closed gate over a real request.
# ---------------------------------------------------------------------------


@override_settings(DEBUG=False)
def test_debug_false_bare_class_entry_withholds_the_payload_and_warns(
    install_probe_schema: _InstallProbeSchema,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A production schema that lists the class gets NO payload and ONE warning.

    The ubiquitous spelling ``extensions=[DjangoDebugExtension]`` is what a
    deployment copies out of a tutorial; under ``settings.DEBUG`` false it must
    publish nothing while leaving the operation's own ``data`` intact, and it
    must say so in the log rather than only through an absent key.
    """
    install_probe_schema([DjangoDebugExtension])
    client = TestClient()

    with caplog.at_level(logging.WARNING, logger="django_strawberry_framework"):
        res = client.query("query { __typename }")

    assert res.data == {"__typename": "Query"}  # the operation is unaffected
    assert "debug" not in (res.extensions or {})
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING and record.name == "django_strawberry_framework"
    ]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "allow_unsafe_production" in message
    assert "withheld" in message


@pytest.mark.parametrize(
    "debug_value",
    [
        pytest.param("False", id="string-false"),
        pytest.param(1, id="truthy-int"),
        pytest.param(object(), id="object"),
    ],
)
def test_a_malformed_debug_setting_stays_fail_closed_on_the_bare_class_entry(
    install_probe_schema: _InstallProbeSchema,
    debug_value: object,
) -> None:
    """Only the exact boolean ``True`` may enable disclosure on a bare class entry.

    ``"False"`` and ``1`` are truthy, so a ``if settings.DEBUG`` gate would
    publish. Toolbar middleware is dropped because those values are also
    truthy for Django's toolbar callback, which would look up ``djdt`` routes
    the probe URLconf never mounted.
    """
    install_probe_schema([DjangoDebugExtension])
    client = TestClient()

    with override_settings(
        DEBUG=debug_value,
        MIDDLEWARE=middleware_without_debug_toolbar(),
    ):
        res = client.query("query { __typename }")

    assert res.data == {"__typename": "Query"}
    assert "debug" not in (res.extensions or {})


@override_settings(DEBUG=False)
def test_acknowledged_factory_publishes_the_payload_under_debug_false(
    install_probe_schema: _InstallProbeSchema,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The acknowledgement factory is the deliberate opt-out - payload published, no warning."""
    install_probe_schema([_acknowledged_debug])
    client = TestClient()

    with caplog.at_level(logging.WARNING, logger="django_strawberry_framework"):
        res = client.query("query { __typename }")

    assert _debug(res) == {"sql": [], "exceptions": []}
    assert [
        record for record in caplog.records if record.name == "django_strawberry_framework"
    ] == []


@override_settings(DEBUG=False)
def test_acknowledged_factory_keeps_one_instance_per_operation(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """A factory entry is still fresh per operation: no payload leaks into the next request."""
    install_probe_schema([_acknowledged_debug])
    client = TestClient()

    failing = client.query("query { boom }", assert_no_errors=False)
    clean = client.query("query { __typename }")

    assert [row["message"] for row in _rows(_debug(failing), "exceptions")] == ["division by zero"]
    # The second operation's payload is its own - not the first operation's stash.
    assert _debug(clean) == {"sql": [], "exceptions": []}


# ---------------------------------------------------------------------------
# spec-048 Decision 6 - the caps are wired into a real operation's
# published payload, not merely available as a helper.
# ---------------------------------------------------------------------------


def test_over_cap_exception_message_is_truncated_in_the_published_payload(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """A real resolver raise past the message cap reaches the wire cut and marked."""
    install_probe_schema([_acknowledged_debug])
    client = TestClient()

    res = client.query("query { hugeBoom }", assert_no_errors=False)

    assert res.errors
    rows = _rows(_debug(res), "exceptions")
    assert len(rows) == 1
    message = json_str(rows, 0, "message")
    assert message == "x" * _EXCEPTION_MESSAGE_CAP + _TRUNCATION_MARKER
    assert message.endswith(_TRUNCATION_MARKER)
    assert json_at(rows, 0, "excType") == "<class 'ValueError'>"


# ---------------------------------------------------------------------------
# Scenario 7, project half - the shipped aggregate fakeshop schema stays debug-free.
# ---------------------------------------------------------------------------


@pytest.mark.urls("config.urls")
def test_project_graphql_endpoint_publishes_no_debug_key() -> None:
    """The real ``/graphql/`` must never carry the diagnostic - the probe URLconf owns it.

    The function-level ``urls`` mark overrides this module's, so the request
    reaches the project's own shipped schema rather than the probe holder.
    """
    client = TestClient()

    res = client.query("query { __typename }")

    assert res.data == {"__typename": "Query"}
    assert "debug" not in (res.extensions or {})


# ---------------------------------------------------------------------------
# The payload belongs to the operation - entry spellings that resolve to ONE
# object every operation (spec-044 Decision 6).
# ---------------------------------------------------------------------------


def _shared_entry(spelling: str) -> Callable[[], DjangoDebugExtension]:
    """The ``extensions=[...]`` entry that spells ``spelling``.

    The bare-instance spelling is deliberately absent. Strawberry deprecated
    passing an instance and answers it with a ``DeprecationWarning``, which
    ``pytest.ini``'s ``filterwarnings = error`` makes fatal - the reading
    ``scripts/check_source_rules.py::optimizer_entries`` already states. A factory
    over a singleton is the supported spelling of the same shape: both resolve to
    ONE object every operation, which is the property this scenario is about.
    """
    if spelling == "singleton-factory":
        return lambda: _SHARED_DEBUG
    return _acknowledged_debug


@override_settings(DEBUG=False)
@pytest.mark.django_db
@pytest.mark.parametrize(
    "spelling",
    ["singleton-factory", "fresh-factory"],
    ids=["singleton-factory", "fresh-factory-control"],
)
def test_a_parse_failure_never_republishes_the_previous_operations_payload(
    install_probe_schema: _InstallProbeSchema,
    spelling: str,
) -> None:
    """The payload belongs to the operation that built it, not to the extension.

    A document the server could not parse ran no SQL and raised nothing, so the
    response carries no ``debug`` key at all. On an entry that resolves to one
    object every operation - which a factory over a singleton is, and which is
    the supported spelling of that shape - a payload left on that object would
    be published with the refusal, and a client would read the SQL of somebody
    else's request off an error response. The fresh-factory row is the control:
    its instance is per operation, so it could never have shown one.
    """
    install_probe_schema([_shared_entry(spelling)])
    client = TestClient()

    first = client.query("query { __typename }")
    assert _debug(first) == {"sql": [], "exceptions": []}

    failed = client.query("query { this is not a document", assert_no_errors=False)

    assert failed.errors is not None
    assert "debug" not in (failed.extensions or {})


# ---------------------------------------------------------------------------
# Hook ordering: what a sibling extension's position decides about the payload.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extensions", "exceptions"),
    [
        pytest.param(
            [MaskErrors, _acknowledged_debug],
            [("<class 'ZeroDivisionError'>", "division by zero")],
            id="debug-after-masking",
        ),
        pytest.param([_acknowledged_debug, MaskErrors], [], id="debug-before-masking"),
    ],
)
def test_mask_errors_ordering_controls_exception_visibility(
    install_probe_schema: _InstallProbeSchema,
    extensions: list[_ExtensionEntry],
    exceptions: list[tuple[str, str]],
) -> None:
    """A masking extension listed AFTER debug strips the originals before debug reads them.

    Teardowns unwind LIFO. Listed after ``MaskErrors``, debug tears down first
    and its exception row carries the original; listed before it, masking has
    already replaced the error and dropped ``original_error``, so debug's
    exception list is empty. The client reads the masked message either way.
    """
    install_probe_schema(extensions)

    res = TestClient().query("{ boom }", assert_no_errors=False)

    assert [error.get("message") for error in res.errors or []] == ["Unexpected error."]
    rows = _rows(_debug(res), "exceptions")
    assert [(row["excType"], row["message"]) for row in rows] == exceptions


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("extensions", "captured"),
    [
        pytest.param(
            [_acknowledged_debug, _MarkerSQLExtension],
            ["SELECT 31", "SELECT 32"],
            id="debug-listed-first",
        ),
        pytest.param([_MarkerSQLExtension, _acknowledged_debug], [], id="debug-listed-second"),
    ],
)
def test_sibling_hook_sql_capture_is_list_order_dependent(
    install_probe_schema: _InstallProbeSchema,
    extensions: list[_ExtensionEntry],
    captured: list[str],
) -> None:
    """A sibling's hook SQL is captured only inside debug's own bracket.

    Listed first, debug enters before and tears down after the sibling, so both
    of the sibling's markers fall inside its capture interval; listed second, the
    sibling's setup runs before debug acquires and its teardown after debug
    releases, so neither is captured.
    """
    install_probe_schema(extensions)

    res = TestClient().query("{ __typename }")

    statements = [json_str(row, "sql") for row in _rows(_debug(res), "sql")]
    markers = [
        marker for marker in ("SELECT 31", "SELECT 32") if any(marker in s for s in statements)
    ]
    assert markers == captured


# ---------------------------------------------------------------------------
# The bracket ends with the operation even when a later extension's setup raises.
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _no_cyclic_collection() -> Generator[None, None, None]:
    """Hold off the cyclic collector, so only the operation itself can release the bracket.

    A hook left suspended by a refused operation sits in a reference cycle with
    the refusal's traceback; a collection between the request and the assertion
    would close it and hide whether the operation released its own bracket.
    """
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()
        _ = gc.collect()


def _first_error_code(errors: Sequence[object] | None) -> object:
    """The first error's ``extensions.code``."""
    assert errors, errors
    return json_at(errors[0], "extensions", "code")


def _coordinator_state() -> tuple[object, object]:
    """Every connection inside a debug bracket, with its depth, and its saved flag."""
    return dict(debug_module._coordinator._active), dict(debug_module._coordinator._saved)


def _bracket_state() -> tuple[object, bool]:
    """The coordinator's state and the default connection's flag."""
    return _coordinator_state(), connection.force_debug_cursor


def test_a_document_refused_before_parsing_releases_the_debug_bracket(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """The resource policy's pre-parse refusal ends debug's bracket and publishes no payload."""
    install_probe_schema([_acknowledged_debug])
    before = _bracket_state()

    with _no_cyclic_collection():
        res = TestClient().query(_TOO_DEEP_DOCUMENT, assert_no_errors=False)

        assert _first_error_code(res.errors) == "RESOURCE_LIMIT_EXCEEDED"
        assert "debug" not in (res.extensions or {})
        assert _bracket_state() == before


async def test_an_async_document_refused_before_parsing_releases_the_debug_bracket(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """The same refusal over the async view: no connection left in a bracket, no payload."""
    install_probe_schema([_acknowledged_debug])
    before = _coordinator_state()

    with _no_cyclic_collection():
        res = await AsyncTestClient().query(
            _TOO_DEEP_DOCUMENT,
            assert_no_errors=False,
            url="/graphql-async/",
        )

        assert _first_error_code(res.errors) == "RESOURCE_LIMIT_EXCEEDED"
        assert "debug" not in (res.extensions or {})
        assert _coordinator_state() == before


def test_a_later_extension_refusing_at_operation_start_releases_the_debug_bracket(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """A consumer extension listed after debug that raises in its setup still ends debug's bracket."""
    install_probe_schema([_acknowledged_debug, _RefusingSetup])
    before = _bracket_state()

    with _no_cyclic_collection():
        res = TestClient().query("{ __typename }", assert_no_errors=False)

        assert res.errors
        assert _bracket_state() == before


def test_a_refusal_outranks_an_earlier_extensions_failing_teardown(
    install_probe_schema: _InstallProbeSchema,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A refused setup unwinds the hooks before it, and stays the error the client reads.

    The sibling's own cleanup failure is logged, and debug's bracket, entered
    before the sibling, is still released.
    """
    install_probe_schema([_acknowledged_debug, _RaisingCleanup])
    before = _bracket_state()

    with _no_cyclic_collection():
        res = TestClient().query(_TOO_DEEP_DOCUMENT, assert_no_errors=False)

        assert _first_error_code(res.errors) == "RESOURCE_LIMIT_EXCEEDED"
        assert _bracket_state() == before
    assert "teardown failed after a later one's setup did" in caplog.text


async def test_an_async_refusal_outranks_an_earlier_extensions_failing_teardown(
    install_probe_schema: _InstallProbeSchema,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The same refusal over the async view."""
    install_probe_schema([_acknowledged_debug, _RaisingCleanup])
    before = _coordinator_state()

    with _no_cyclic_collection():
        res = await AsyncTestClient().query(
            _TOO_DEEP_DOCUMENT,
            assert_no_errors=False,
            url="/graphql-async/",
        )

        assert _first_error_code(res.errors) == "RESOURCE_LIMIT_EXCEEDED"
        assert _coordinator_state() == before
    assert "teardown failed after a later one's setup did" in caplog.text


@pytest.mark.django_db
def test_a_refused_inner_operation_leaves_the_outer_bracket_to_the_outer_operation(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """An inner operation refused before parsing gives back its own bracket, not the outer one's.

    The outer operation keeps capturing after the inner refusal, and once it ends
    no connection is left inside a bracket.
    """
    seed_data(1)
    install_probe_schema([_acknowledged_debug])
    before = _bracket_state()

    with _no_cyclic_collection():
        res = TestClient().query("{ nestedRefusal allCategories { edges { node { name } } } }")

        assert json_at(res.data or {}, "nestedRefusal") == 1
        statements = [json_str(row, "sql") for row in _rows(_debug(res), "sql")]
        assert any("products_category" in statement for statement in statements), statements
        assert _bracket_state() == before


# ---------------------------------------------------------------------------
# The early-return + raising-teardown recovery path: no ``debug`` key for an
# operation that never executed, however often the results are read.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "document",
    ["{ definitelyNotAField }", "{ __typename"],
    ids=["validation", "parse"],
)
def test_an_early_return_with_a_raising_teardown_publishes_no_debug_key(
    install_probe_schema: _InstallProbeSchema,
    document: str,
) -> None:
    """The recovery path's second results read must not publish ``debug``.

    A parse or validation failure returns early, reading the extension results
    inside the operation; the sibling's raising teardown then sends the engine
    down its recovery path, which reads them again. Nothing executed, so the
    payload is stashed only for a real execution result and both reads answer
    nothing.
    """
    install_probe_schema([_RaisingTeardown, _acknowledged_debug])

    res = TestClient().query(document, assert_no_errors=False)

    assert res.errors
    assert "debug" not in (res.extensions or {})


async def test_an_async_validation_failure_with_a_raising_teardown_publishes_no_debug_key(
    install_probe_schema: _InstallProbeSchema,
) -> None:
    """The async engine's pre-execution error object is not mistaken for an execution result.

    Async validation assigns a ``PreExecutionError`` to the execution context's
    result before teardown; the recovery path's second results read must still
    publish no ``debug`` key.
    """
    install_probe_schema([_RaisingTeardown, _acknowledged_debug])

    res = await AsyncTestClient().query(
        "{ definitelyNotAField }",
        assert_no_errors=False,
        url="/graphql-async/",
    )

    assert res.errors
    assert "debug" not in (res.extensions or {})


# ---------------------------------------------------------------------------
# spec-048 Decision 5 - a non-bool acknowledgement never arms the disclosure.
# ---------------------------------------------------------------------------


@override_settings(DEBUG=False)
def test_a_refused_acknowledgement_on_a_plain_schema_raises_to_the_caller() -> None:
    """On a plain ``strawberry.Schema`` the construction error itself is the observable.

    No ``DjangoSchema`` stands between upstream's per-operation extension
    resolution and the view, so the ``ConfigurationError`` the misspelled
    acknowledgement raises escapes the request rather than any operation running
    with the disclosure armed.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        TestClient().query("{ ok }", url="/graphql-plain/")

    assert str(excinfo.value) == _REFUSED_ACKNOWLEDGEMENT_MESSAGE
